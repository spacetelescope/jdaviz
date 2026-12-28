import threading
import time
import warnings
from functools import cached_property

import numpy as np
from astropy import units as u
from astropy.units import UnitsWarning
from glue.core.message import DataCollectionAddMessage, DataCollectionDeleteMessage
from traitlets import Bool, Int, Unicode, observe

from jdaviz.configs.cubeviz.plugins.viewers import (
    WithSliceIndicator, WithSliceSelection,
    CubevizImageView, CubevizProfileView
)
from jdaviz.configs.cubeviz.helper import _spectral_axis_names
from jdaviz.configs.rampviz.helper import _temporal_axis_names
from jdaviz.configs.rampviz.plugins.viewers import RampvizImageView, RampvizProfileView
from jdaviz.configs.specviz.plugins.viewers import Spectrum1DViewer
from jdaviz.core.custom_traitlets import FloatHandleEmpty
from jdaviz.core.events import (AddDataMessage, RemoveDataMessage, SliceToolStateMessage,
                                SliceSelectSliceMessage, SliceValueUpdatedMessage,
                                NewViewerMessage, ViewerAddedMessage,
                                GlobalDisplayUnitChanged, ChangeRefDataMessage)
from jdaviz.core.registries import tray_registry
from jdaviz.core.template_mixin import PluginTemplateMixin, ViewerSelectMixin
from jdaviz.core.unit_conversion_utils import spectral_unit_conversion
from jdaviz.core.user_api import PluginUserApi


__all__ = ['BaseSlicePlugin', 'SpectralSlice', 'RampSlice']


class BaseSlicePlugin(PluginTemplateMixin, ViewerSelectMixin):
    """
    See the :ref:`Slice Plugin Documentation <slice>` for more details.

    Only the following attributes and methods are available through the
    :ref:`public plugin API <plugin-apis>`:

    * :meth:`~jdaviz.core.template_mixin.PluginTemplateMixin.show`
    * :meth:`~jdaviz.core.template_mixin.PluginTemplateMixin.open_in_tray`
    * :meth:`~jdaviz.core.template_mixin.PluginTemplateMixin.close_in_tray`
    * ``value``
      Value (wavelength or frequency) of the current slice.  When setting this directly, it will
      update automatically to the value corresponding to the nearest slice, if ``snap_to_slice`` is
      enabled.
    * ``show_indicator``
      Whether to show indicator in spectral viewer when slice tool is inactive.
    * ``show_value``
      Whether to show slice value in label to right of indicator.
    """

    cube_data_exists = Bool(False).tag(sync=True)
    cube_viewer_exists = Bool(True).tag(sync=True)

    allow_disable_snapping = Bool(False).tag(sync=True)  # noqa internal use to show and allow disabling snap-to-slice

    template_file = __file__, "slice.vue"
    value = FloatHandleEmpty().tag(sync=True)
    value_label = Unicode("Value").tag(sync=True)
    value_unit = Unicode("").tag(sync=True)
    value_editing = Bool(False).tag(sync=True)  # whether the value input is actively being edited

    slider_throttle = Int(200).tag(sync=True)  # milliseconds

    snap_to_slice = Bool(True).tag(sync=True)
    show_indicator = Bool(True).tag(sync=True)
    show_value = Bool(True).tag(sync=True)

    is_playing = Bool(False).tag(sync=True)
    play_interval = Int(200).tag(sync=True)  # milliseconds

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        self.viewer.add_filter('is_slice_selection_viewer')

        # description displayed under plugin title in tray
        self._plugin_description = 'Select and interact with slice of cube in image viewers.'
        if self.config == 'deconfigged':
            self.docs_link = f'https://jdaviz.readthedocs.io/en/{self.vdocs}/plugins/spectral_slice.html'  # noqa

        self._cached_properties = ['valid_selection_values', 'valid_selection_values_sorted',
                                   'valid_indicator_values', 'valid_indicator_values_sorted',
                                   'valid_values', 'valid_values_sorted']

        self._indicator_initialized = False
        self._player = None

        # Subscribe to requests from the helper to change the slice across all viewers
        self.session.hub.subscribe(self, SliceSelectSliceMessage,
                                   handler=self._on_select_slice_message)

        # Listen for new viewers/data.
        self.session.hub.subscribe(self, ViewerAddedMessage,
                                   handler=self._on_viewer_added)
        self.hub.subscribe(self, AddDataMessage,
                           handler=self._on_add_data)
        self.hub.subscribe(self, RemoveDataMessage,
                           handler=lambda _: self._clear_cache())
        self.hub.subscribe(self, ChangeRefDataMessage,
                           handler=self._on_refdata_change)
        self.hub.subscribe(self, DataCollectionAddMessage,
                           handler=self._check_if_cube_data_exists)
        self.hub.subscribe(self, DataCollectionDeleteMessage,
                           handler=self._check_if_cube_data_exists)

        # connect any pre-existing viewers
        for viewer in self._app._viewer_store.values():
            self._connect_viewer(viewer)

        # initialize if cube viewer exists
        self._check_if_cube_data_exists()
        self._check_if_cube_viewer_exists()

        # update internal value (wavelength/frequency) when x display unit is changed
        # so that the current slice number is preserved
        self.session.hub.subscribe(self, GlobalDisplayUnitChanged,
                                   handler=self._on_global_display_unit_changed)
        self._initialize_location()

        self.docs_description = ''

        if self.config == "deconfigged":
            self.observe_traitlets_for_relevancy(traitlets_to_observe=['viewer_items'])

    @property
    def _cube_viewer_default_label(self):
        if hasattr(self.app, '_jdaviz_helper') and self._app._jdaviz_helper is not None:
            return getattr(self._app._jdaviz_helper, '_cube_viewer_default_label')
        return tuple()

    @property
    def _cube_viewer_cls(self):
        if hasattr(self.app, '_jdaviz_helper') and self._app._jdaviz_helper is not None:
            return getattr(self._app._jdaviz_helper, '_cube_viewer_cls')
        return tuple()

    def _initialize_location(self, *args):
        # initialize value_unit (this has to wait until data is loaded to an existing
        # slice_indicator_viewer, so we'll keep trying until it is set - after that, changes
        # will be handled by a change to global display units)
        if not self.value_unit:
            for viewer in self.slice_indicator_viewers:
                # ignore while x_display_unit is unset
                if getattr(viewer.state, 'x_display_unit', None) is not None:
                    self.value_unit = viewer.state.x_display_unit
                    break

        if self._indicator_initialized:
            return

        # set initial value (and snap to nearest point, if enabled)
        # we'll loop over all slice indicator viewers and their layers
        # and just use the first layer with data.  Once initialized, this logic will be
        # skipped going forward to not change any user selection (so will default to the
        # middle of the first found layer)
        self._clear_cache()
        for viewer in self.slice_indicator_viewers:
            x_att_pixel = getattr(viewer.state, 'x_att_pixel', None)
            x_att_pixel_str = str(x_att_pixel) if x_att_pixel is not None else ''
            if (str(viewer.state.x_att) not in self.valid_slice_att_names and
                    x_att_pixel_str not in self.valid_slice_att_names):
                # avoid setting value to degs, before x_att is changed to wavelength, for example
                continue
            if (self._app._get_display_unit(viewer.slice_display_unit_name) == ''
                    and not isinstance(viewer, RampvizProfileView)):
                # viewer is not ready to retrieve slice_values in display units
                continue
            slice_values = viewer.slice_values
            if len(slice_values):
                self.value = float(slice_values[int(len(slice_values)/2)])
                self._indicator_initialized = True
                return

    @property
    def slice_display_unit_name(self):
        raise NotImplementedError("slice_display_unit_name must be implemented in subclass")

    @property
    def valid_slice_att_names(self):
        raise NotImplementedError("valid_slice_att_names must be implemented in subclass")

    @property
    def slice_selection_viewers(self):
        return [v for v in self._app._viewer_store.values() if isinstance(v, WithSliceSelection)]

    @property
    def slice_indicator_viewers(self):
        return [v for v in self._app._viewer_store.values() if isinstance(v, WithSliceIndicator)]

    @property
    def user_api(self):
        expose = ['value', 'show_indicator', 'show_value']
        if self.allow_disable_snapping:
            expose += ['snap_to_slice']
        return PluginUserApi(self, expose=expose)

    @observe('viewer_items')
    def _set_relevant(self, *args):
        if not len(self.viewer_items):
            self.irrelevant_msg = 'No valid viewers'
        else:
            self.irrelevant_msg = ''

    def _check_if_cube_viewer_exists(self, *args):
        if len(self.viewer.choices) > 0:
            self.cube_viewer_exists = True
            return
        self.cube_viewer_exists = False

    def _is_cube_data(self, data):
        return data.ndim == 3

    def _check_if_cube_data_exists(self, *args):
        self.cube_data_exists = any(self._is_cube_data(data)
                                    for data in self._app.data_collection)

    def vue_create_cube_viewer(self, *args):
        cube_data = [data for data in self._app.data_collection
                     if self._is_cube_data(data)]
        if not cube_data:
            return

        cls = self._cube_viewer_cls
        self._app._on_new_viewer(NewViewerMessage(cls, data=None, sender=self.app),
                                 vid=self._cube_viewer_default_label,
                                 name=self._cube_viewer_default_label)

        self._app.set_data_visibility(self._cube_viewer_default_label,
                                      cube_data[0].label, True)

    def _connect_viewer(self, viewer):
        if isinstance(viewer, WithSliceIndicator):
            # NOTE: on first call, this will initialize the indicator itself
            viewer._set_slice_indicator_value(self.value)
        # in the case where x_att is changed after the viewer is added or data is loaded, we
        # may still need to initialize the location to a valid value (with a valid x_att)
        if hasattr(viewer.state, 'x_att'):
            viewer.state.add_callback('x_att', self._initialize_location)

    def _on_viewer_added(self, msg):
        viewer = self._app.get_viewer(msg.viewer_id)
        self._connect_viewer(viewer)
        self._check_if_cube_viewer_exists()

    def _on_viewer_removed(self, msg):
        # subscription to ViewerRemovedMessage inherited from TemplateMixin
        super()._on_viewer_removed(msg)
        self._check_if_cube_viewer_exists()

    def _on_add_data(self, msg):
        self._check_if_cube_viewer_exists()
        self._clear_cache()
        self._initialize_location()
        if isinstance(msg.viewer, WithSliceSelection):
            # instead of just setting viewer.slice_value, we'll make sure the "snapping" logic
            # is updated (if enabled)
            self._on_value_updated({'new': self.value})

    def _on_refdata_change(self, msg):
        # glue resets the slices of a viewer when its reference data changes (e.g. when
        # selecting a different orientation layer), so re-apply the current slice value.
        # Multiple slice plugins can coexist (spectral, ramp, lcviz's time selector), so only
        # act on viewers controlled by this plugin.
        if msg.viewer in self.slice_selection_viewers:
            msg.viewer.slice_value = self.value

    def _on_select_slice_message(self, msg):
        with warnings.catch_warnings():
            warnings.simplefilter('ignore', category=UnitsWarning)
            self.value = float(msg.value)

    def _on_global_display_unit_changed(self, msg):
        if msg.axis != self.slice_display_unit_name:
            return
        self._clear_cache()
        if not self.value_unit:
            self.value_unit = str(msg.unit)
            return
        if not self._indicator_initialized:
            self._initialize_location()
            return
        prev_unit = u.Unit(self.value_unit)
        self.value_unit = str(msg.unit)
        self.value = float(self._convert_value_to_unit(self.value, prev_unit, msg.unit))

    def _convert_value_to_unit(self, value, prev_unit, new_unit):
        return spectral_unit_conversion(value, prev_unit, new_unit)

    def _clear_cache(self, *attrs):
        if not len(attrs):
            attrs = self._cached_properties
        if len(attrs):
            # most internally cached properties rely on
            # viewer slice_values, so let's also clear those caches
            for viewer in self.slice_selection_viewers:
                viewer._clear_cache('slice_values')
        for attr in attrs:
            if attr in self.__dict__:
                del self.__dict__[attr]

    @cached_property
    def valid_selection_values(self):
        # all available slice values from cubes (unsorted)
        viewers = self.slice_selection_viewers
        if not len(viewers):
            return np.array([])
        return np.unique(np.concatenate([viewer.slice_values for viewer in viewers]))

    @cached_property
    def valid_selection_values_sorted(self):
        # all available slice values from cubes (sorted)
        return np.sort(self.valid_selection_values)

    @cached_property
    def valid_indicator_values(self):
        # all x-values in indicator viewers (unsorted)
        viewers = self.slice_indicator_viewers
        if not len(viewers):
            return np.array([])
        return np.unique(np.concatenate([viewer.slice_values for viewer in viewers]))

    @cached_property
    def valid_indicator_values_sorted(self):
        return np.sort(self.valid_indicator_values)

    @cached_property
    def valid_values(self):
        return self.valid_selection_values if self.cube_viewer_exists else self.valid_indicator_values  # noqa

    @cached_property
    def valid_values_sorted(self):
        return self.valid_selection_values_sorted if self.cube_viewer_exists else self.valid_indicator_values_sorted  # noqa

    @observe('value')
    def _on_value_updated(self, event):
        # convert to float (JS handles stripping any invalid characters)
        if not isinstance(event.get('new'), float):
            try:
                self.value = float(event.get('new'))
            except ValueError:
                return
            return
        if self.snap_to_slice and not self.value_editing:
            valid_values = self.valid_selection_values
            if len(valid_values):
                closest_ind = np.argmin(abs(valid_values - self.value))
                closest_value = valid_values[closest_ind]
                if self.value != closest_value:
                    # cast to float in case closest_value is an integer (which would otherwise
                    # raise an error with setting to the float traitlet)
                    self.value = float(closest_value)
                    # will trigger another call to this method
                    return
        for viewer in self.slice_indicator_viewers:
            viewer._set_slice_indicator_value(self.value)
        for viewer in self.slice_selection_viewers:
            viewer.slice_value = self.value

        self.hub.broadcast(SliceValueUpdatedMessage(value=self.value,
                                                    value_unit=self.value_unit,
                                                    sender=self))

    @observe('snap_to_slice', 'value_editing')
    def _on_snap_to_slice_changed(self, event):
        if self.snap_to_slice and not self.value_editing:
            self._on_value_updated({'new': self.value})

    @observe('show_indicator', 'show_value')
    def _on_setting_changed(self, event):
        msg = SliceToolStateMessage({event['name']: event['new']}, viewer=None, sender=self)
        self.session.hub.broadcast(msg)

    def vue_goto_first(self, *args):
        if self.is_playing:
            return
        self.value = float(np.nanmin(self.valid_values))

    def vue_goto_last(self, *args):
        if self.is_playing:
            return
        self.value = float(np.nanmax(self.valid_values))

    def vue_play_prev(self, *args):
        if self.is_playing:
            return
        valid_values = self.valid_values_sorted
        if not len(valid_values):
            return
        current_ind = np.argmin(abs(valid_values - self.value))
        if current_ind == 0:
            # wrap
            self.value = float(valid_values[len(valid_values) - 1])
        else:
            self.value = float(valid_values[current_ind - 1])

    def vue_play_next(self, *args):
        if self.is_playing:
            return
        valid_values = self.valid_values_sorted
        if not len(valid_values):
            return
        current_ind = np.argmin(abs(valid_values - self.value))
        if len(valid_values) <= current_ind + 1:
            # wrap
            self.value = float(valid_values[0])
        else:
            self.value = float(valid_values[current_ind + 1])

    def _player_worker(self):
        ts = float(self.play_interval) * 1e-3  # ms to s
        valid_values = self.valid_values_sorted
        if not len(valid_values):
            self.is_playing = False
            return
        while self.is_playing:
            # recompute current_ind in case user has moved slider
            # could optimize this by only recomputing after a select slice message
            # (will only make a difference if argmin becomes approaches play_interval)
            current_ind = np.argmin(abs(valid_values - self.value))
            if len(valid_values) <= current_ind + 1:
                # wrap
                self.value = float(valid_values[0])
            else:
                self.value = float(valid_values[current_ind + 1])
            time.sleep(ts)

    def vue_play_start_stop(self, *args):
        if self.is_playing:  # Stop
            if self._player:
                if self._player.is_alive():
                    self._player.join(timeout=0)
                self._player = None
            self.is_playing = False
            return

        if len(self.slice_indicator_viewers) == 0 and len(self.slice_selection_viewers) == 0:
            return
        if not len(self.valid_values_sorted):
            return

        # Start
        self.is_playing = True
        self._player = threading.Thread(target=self._player_worker)
        self._player.start()


@tray_registry('cube-slice', label="Spectral Slice", category="app:options")
class SpectralSlice(BaseSlicePlugin):
    _cube_viewer_cls = CubevizImageView
    _cube_viewer_default_label = 'cube'

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.plugin_key = "Spectral Slice"
        self._plugin_description = 'Select spectral cube slice across all viewers.'
        self.docs_description = 'The slice can also be changed interactively\
                                 in the spectrum viewer by activating the slice tool.'
        self.allow_disable_snapping = False

        self.viewer.add_filter(lambda viewer: isinstance(viewer, (CubevizImageView, CubevizProfileView)))  # noqa
        if self.config == 'deconfigged':
            self.hub.subscribe(self, RemoveDataMessage, handler=self._set_relevant)
        self._set_relevant()

    @observe('viewer_items', 'cube_data_exists')
    def _set_relevant(self, *args):
        if (self.config == 'deconfigged' and
                not self.cube_data_exists):
            self.irrelevant_msg = 'No spectral cube data loaded'
            return
        super()._set_relevant(*args)

    def _is_cube_data(self, data):
        return (super()._is_cube_data(data) and
                data.meta.get('_importer') == 'Spectrum3DImporter')

    def _on_add_data(self, msg):
        self._set_relevant()
        super()._on_add_data(msg)

    def _on_select_slice_message(self, msg):
        # Ignore messages from tools in non-cubeviz viewers (e.g. the time slice tool
        # in an lcviz TimeScatterView), so that spectral and temporal slices remain
        # independent when multiple viewer types coexist in a deconfigged app.
        # Use type() rather than isinstance() so that lcviz's CubeView (which
        # inherits CubevizImageView) is correctly excluded, and so that
        # Spectrum1DViewer (used directly in deconfigged) is correctly included.
        sender_viewer = getattr(msg.sender, 'viewer', None)
        if sender_viewer is not None and type(sender_viewer) not in (
                CubevizImageView, CubevizProfileView, Spectrum1DViewer):
            return
        super()._on_select_slice_message(msg)

    @property
    def slice_selection_viewers(self):
        # Use type() to exclude lcviz's CubeView, which inherits CubevizImageView
        return [v for v in self._app._viewer_store.values()
                if type(v) is CubevizImageView]

    @property
    def slice_indicator_viewers(self):
        # CubevizProfileView (cubeviz) and Spectrum1DViewer (deconfigged) are the
        # spectral profile viewers; type() excludes any lcviz subclasses
        return [v for v in self._app._viewer_store.values()
                if type(v) in (CubevizProfileView, Spectrum1DViewer)]

    @observe('vdocs')
    def _update_docs_link(self, *args):
        self.docs_link = f'https://jdaviz.readthedocs.io/en/{self.vdocs}/cubeviz/plugins.html#slice'

    @property
    def slice_display_unit_name(self):
        # global display unit "axis" corresponding to the slice axis
        # global display unit "axis" corresponding to the slice axis
        return 'spectral'

    @property
    def valid_slice_att_names(self):
        att_names = []
        for dc in self._app.data_collection:
            if dc.ndim == 3 and 'spectral_axis_index' in dc.meta:
                spectral_axis = dc.meta['spectral_axis_index']
                att_names += [f'Pixel Axis {spectral_axis} [x]']
        att_names += _spectral_axis_names

        return att_names


@tray_registry('ramp-slice', label="Ramp Slice", category="app:options")
class RampSlice(BaseSlicePlugin):
    _cube_viewer_cls = RampvizImageView
    _cube_viewer_default_label = 'ramp'

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.plugin_key = "Ramp Slice"
        self._plugin_description = 'Select ramp cube slice across all viewers.'
        self.docs_description = 'The slice can also be changed interactively\
                                 in the integration viewer by activating the slice tool.'
        self.allow_disable_snapping = False

        self.viewer.add_filter(lambda viewer: isinstance(viewer, (RampvizImageView, RampvizProfileView)))  # noqa
        self._set_relevant()

    def _is_cube_data(self, data):
        return (super()._is_cube_data(data) and
                data.meta.get('_importer') == 'RampImporter')

    def _on_select_slice_message(self, msg):
        # Ignore messages from tools in non-rampviz viewers so that ramp and other
        # slice types remain independent when multiple viewer types coexist in a
        # deconfigged app.
        sender_viewer = getattr(msg.sender, 'viewer', None)
        if sender_viewer is not None and type(sender_viewer) not in (
                RampvizImageView, RampvizProfileView):
            return
        super()._on_select_slice_message(msg)

    @property
    def slice_selection_viewers(self):
        return [v for v in self._app._viewer_store.values()
                if type(v) is RampvizImageView]

    @property
    def slice_indicator_viewers(self):
        return [v for v in self._app._viewer_store.values()
                if type(v) is RampvizProfileView]

    @observe('vdocs')
    def _update_docs_link(self, *args):
        self.docs_link = f'https://jdaviz.readthedocs.io/en/{self.vdocs}/cubeviz/plugins.html#slice'

    @property
    def slice_display_unit_name(self):
        # global display unit "axis" corresponding to the slice axis
        return 'temporal'

    @property
    def valid_slice_att_names(self):
        return _temporal_axis_names + ['Pixel Axis 2 [x]']
