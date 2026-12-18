import numpy as np
from astropy import units as u
from astropy.nddata import NDDataArray
from astropy.wcs.wcsapi import BaseHighLevelWCS
from glue.core import Data
from glue.core.component import Component
from glue.core.link_helpers import LinkSame, MultiLink
from glue.core.message import (
    DataCollectionAddMessage, SubsetCreateMessage, SubsetDeleteMessage
)
from glue.core.subset import Subset
from glue.core.subset_group import GroupedSubset
from glue.core.component_link import ComponentLink
from glue.plugins.wcs_autolinking.wcs_autolinking import (WCSLink, AffineLink,
                                                          NoAffineApproximation)
from glue.viewers.image.state import ImageSubsetLayerState
from traitlets import List, Unicode, Bool, Dict, observe

from jdaviz.configs.imviz.wcs_utils import (
    get_compass_info, _get_rotated_nddata_from_label
)
from jdaviz.core.custom_traitlets import FloatHandleEmpty
from jdaviz.core.events import (
    ExitBatchLoadMessage, ChangeRefDataMessage,
    AstrowidgetMarkersChangedMessage, MarkersPluginUpdate,
    SnackbarMessage, ViewerAddedMessage, AddDataMessage, LinkUpdatedMessage
)
from jdaviz.core.registries import tray_registry
from jdaviz.core.template_mixin import (
    PluginTemplateMixin, SelectPluginComponent, LayerSelect, ViewerSelectMixin, AutoTextField
)
from jdaviz.core.user_api import PluginUserApi
from jdaviz.utils import (get_wcs_only_layer_labels, is_wcs_only,
                          layer_is_2d, layer_is_2d_spectrum, layer_is_3d, _wcs_only_label,
                          get_spatial_wcs, get_spatial_shape,
                          viewer_supports_orientation, viewer_orientation_ndim)

__all__ = ['Orientation']

orientation_plugin_label = "Orientation"
base_wcs_layer_label = 'Default orientation'
# image (2D) and cube (3D) viewers use separate orientation layers; the labels of the
# layers used by cube viewers carry this suffix (see ``wcs_layer_label_for_ndim``)
cube_wcs_layer_suffix = ' (cube)'
base_cube_wcs_layer_label = base_wcs_layer_label + cube_wcs_layer_suffix
align_by_msg_to_trait = {'pixels': 'Pixels', 'wcs': 'WCS'}


@tray_registry('imviz-orientation', label=orientation_plugin_label,
               category='app:options')
class Orientation(PluginTemplateMixin, ViewerSelectMixin):
    """
    See the :ref:`Orientation Plugin Documentation <imviz-orientation>` for more details.

    .. note::
       Changing linking after adding markers via
       `~jdaviz.core.astrowidgets_api.AstrowidgetsImageViewerMixin.add_markers` is unsupported and
       will raise an error requiring resetting the markers manually via
       `~jdaviz.core.astrowidgets_api.AstrowidgetsImageViewerMixin.add_markers`
       or clicking a button in the plugin first.

    Only the following attributes and methods are available through the
    :ref:`public plugin API <plugin-apis>`:

    * :meth:`~jdaviz.core.template_mixin.PluginTemplateMixin.show`
    * :meth:`~jdaviz.core.template_mixin.PluginTemplateMixin.open_in_tray`
    * :meth:`~jdaviz.core.template_mixin.PluginTemplateMixin.close_in_tray`
    * ``align_by`` (`~jdaviz.core.template_mixin.SelectPluginComponent`)
    * ``wcs_fast_approximation``
    * :meth:`delete_subsets`
    * ``viewer``
    * ``orientation``
    * ``rotation_angle``
    * ``east_left``
    * :meth:`add_orientation`
    * :meth:`set_north_up_east_left`
    * :meth:`set_north_up_east_right`

    Images (in 2D image viewers) and spectral cubes (in 3D cube viewers) are aligned
    independently: each kind has its own default orientation layer and the orientation
    layers used by cube viewers carry a ``' (cube)'`` suffix in their label.
    """
    template_file = __file__, "orientation.vue"

    # defined as traitlet in addition to global variable above to
    # allow access from UI - reflects the default orientation label for the selected viewer
    base_wcs_layer_label = Unicode(base_wcs_layer_label).tag(sync=True)

    align_by_items = List().tag(sync=True)
    align_by_selected = Unicode().tag(sync=True)
    wcs_use_fallback = Bool(True).tag(sync=True)
    wcs_fast_approximation = Bool(True).tag(sync=True)
    wcs_linking_available = Bool(False).tag(sync=True)

    need_clear_astrowidget_markers = Bool(False).tag(sync=True)
    plugin_markers_exist = Bool(False).tag(sync=True)
    linking_in_progress = Bool(False).tag(sync=True)
    need_clear_subsets = Bool(False).tag(sync=True)
    show_subset_warning = Bool(False).tag(sync=True)
    cube_is_loaded = Bool(False).tag(sync=True)

    # this `rotation_angle` traitlet contains the contents of
    # the orientation plugin's `Rotation angle` user input textbox,
    # it is *not* necessarily the current rotation state of the viewer
    rotation_angle = FloatHandleEmpty(0).tag(sync=True)
    east_left = Bool(True).tag(sync=True)  # set convention for east left of north

    icons = Dict().tag(sync=True)

    orientation_layer_items = List().tag(sync=True)
    orientation_layer_selected = Unicode().tag(sync=True)

    new_layer_label = Unicode().tag(sync=True)
    new_layer_label_default = Unicode().tag(sync=True)
    new_layer_label_auto = Bool(True).tag(sync=True)

    multiselect = Bool(False).tag(sync=True)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        # description displayed under plugin title in tray
        self._plugin_description = 'Rotate image viewer orientation and choose alignment (pixel or sky).'  # noqa

        self.docs_description = "Control how images are aligned (by pixel or WCS) and set the orientation/rotation of the viewer."  # noqa
        if self.config == 'deconfigged':
            self.docs_link = f'https://jdaviz.readthedocs.io/en/{self.vdocs}/plugins/orientation.html'  # noqa

        self.viewer._allow_multiselect = False
        self.viewer.add_filter('supports_orientation', 'reference_has_wcs')

        self.icons = {k: v for k, v in self._app.state.icons.items()}

        self.align_by = SelectPluginComponent(self,
                                              items='align_by_items',
                                              selected='align_by_selected',
                                              manual_options=['Pixels', 'WCS'])

        self.orientation = LayerSelect(
            self, 'orientation_layer_items', 'orientation_layer_selected', 'viewer_selected',
            'multiselect', only_wcs_layers=True
        )
        self.orientation_layer_label = AutoTextField(
            self, 'new_layer_label', 'new_layer_label_default', 'new_layer_label_auto', None
        )
        self.hub.subscribe(self, DataCollectionAddMessage,
                           handler=self._on_new_app_data)

        self.hub.subscribe(self, ExitBatchLoadMessage,
                           handler=self._on_new_app_data)

        self.hub.subscribe(self, AstrowidgetMarkersChangedMessage,
                           handler=self._on_astrowidget_markers_changed)

        self.hub.subscribe(self, MarkersPluginUpdate,
                           handler=self._on_markers_plugin_update)

        self.hub.subscribe(self, ChangeRefDataMessage,
                           handler=self._on_refdata_change)

        self.hub.subscribe(self, SubsetCreateMessage,
                           handler=self._on_subset_change)

        self.hub.subscribe(self, SubsetDeleteMessage,
                           handler=self._on_subset_change)

        self.hub.subscribe(self, ViewerAddedMessage,
                           handler=self._on_viewer_added)

        self.hub.subscribe(self, AddDataMessage,
                           handler=self._on_data_add_to_viewer)

        self._update_layer_label_default()

        if self._app.config == 'deconfigged':
            self.observe_traitlets_for_relevancy(traitlets_to_observe=['viewer_items'])

    @property
    def _selected_viewer_ndim(self):
        # dimensionality of the data (and orientation layers) of the selected viewer
        viewer = self.viewer.selected_obj if hasattr(self, 'viewer') else None
        return viewer_orientation_ndim(viewer) if viewer is not None else 2

    @observe('viewer_selected')
    def _update_base_wcs_layer_label(self, *args):
        if not hasattr(self, 'viewer'):
            return
        self.base_wcs_layer_label = default_orientation_label(self._selected_viewer_ndim)

    @property
    def user_api(self):
        return PluginUserApi(
            self,
            expose=(
                'align_by', 'wcs_fast_approximation',
                'delete_subsets', 'viewer', 'orientation',
                'rotation_angle', 'east_left', 'add_orientation',
                'set_north_up_east_left', 'set_north_up_east_right'
            )
        )

    def _link_image_data(self):
        if len(self.irrelevant_msg) or getattr(self, '_linking_data', False):
            # linking is re-triggered while already in progress (e.g. by the data collection
            # message of a newly created orientation layer): the outer call handles it
            return
        self._linking_data = True
        self.linking_in_progress = True
        try:
            align_by = self.align_by.selected.lower()
            link_image_data(
                self.app,
                align_by=align_by,
                wcs_fallback_scheme='pixels' if self.wcs_use_fallback else None,
                wcs_fast_approximation=self.wcs_fast_approximation,
                error_on_fail=False)
        except Exception:  # pragma: no cover
            raise
        else:
            # Only broadcast after success.
            self._app.hub.broadcast(LinkUpdatedMessage(
                align_by, self.wcs_use_fallback, self.wcs_fast_approximation, sender=self.app))
            self.orientation._update_items()
        finally:
            self._linking_data = False
            self.linking_in_progress = False

    def _check_if_data_with_wcs_exists(self):
        for data in self._app.data_collection:
            if _data_has_spatial_wcs(data):
                self.wcs_linking_available = True
                return
        self.wcs_linking_available = False

    def _on_new_app_data(self, msg):
        if self._app._jdaviz_helper._in_batch_load > 0:
            return
        if isinstance(msg, DataCollectionAddMessage):
            if msg.data.meta.get('_importer') != 'SourceCatalogImporter':
                components = [str(comp) for comp in msg.data.main_components]
                if "ra" in components or "Lon" in components:
                    # linking currently removes any markers, so we want to skip
                    # linking immediately after new markers are added. Check if
                    # data was added by the Source Catalog importer because these
                    # may have columns called 'ra' or "Lon". Eventually we'll
                    # probably want to support linking WITH markers, at which point
                    # this if-statement should be removed.
                    return
        self._link_image_data()
        self._check_if_data_with_wcs_exists()

    def _on_astrowidget_markers_changed(self, msg):
        self.need_clear_astrowidget_markers = msg.has_markers

    def _on_markers_plugin_update(self, msg):
        self.plugin_markers_exist = msg.table_length > 0

    @observe('align_by_selected', 'wcs_use_fallback', 'wcs_fast_approximation')
    def _update_link(self, msg={}):
        """Run link_image_data with the selected parameters."""
        if not hasattr(self, 'align_by'):
            # could happen before plugin is fully initialized
            return

        if msg.get('name', None) == 'wcs_fast_approximation' and self.align_by.selected == 'Pixels':  # noqa
            # approximation doesn't apply, avoid updating when not necessary!
            return

        if self.linking_in_progress:
            return

        self.linking_in_progress = True  # Prevent recursion

        if self.need_clear_subsets:
            setattr(self, msg.get('name'), msg.get('old'))
            self.linking_in_progress = False

            raise ValueError("Link type can only be changed after existing subsets "
                             f"are deleted, but {len(self._app.data_collection.subset_groups)} "
                             f"subset(s) still exist. To delete them, you can use "
                             f"`delete_subsets()` from the plugin API.")

        if self.need_clear_astrowidget_markers:
            setattr(self, msg.get('name'), msg.get('old'))
            self.linking_in_progress = False
            raise ValueError(f"cannot change linking with markers present (value reverted to "
                             f"'{msg.get('old')}'), call viewer.reset_markers()")

        if self.align_by.selected == 'Pixels':
            self.wcs_fast_approximation = True

        self._link_image_data()
        # NOTE: _link_image_data will reset linking_in_progress to False

        # load data into the viewer that are now compatible with the
        # new link type, remove data from the viewer that are now
        # incompatible:
        wcs_linked = self.align_by.selected == 'WCS'
        viewer_selected = self._app.get_viewer(self.viewer.selected)
        if viewer_selected is None:
            self.linking_in_progress = False
            return
        data_in_viewer = self._app.get_viewer(viewer_selected.reference).data()

        for data in self._app.data_collection:
            is_wcs_only = data.meta.get(_wcs_only_label, False)
            has_wcs = _data_has_spatial_wcs(data)
            if not is_wcs_only:
                if data in data_in_viewer and wcs_linked and not has_wcs:
                    # data is in viewer but must be removed:
                    self._app.remove_data_from_viewer(viewer_selected.reference, data.label)
                    self.hub.broadcast(SnackbarMessage(
                        f"Data '{data.label}' does not have a valid WCS - removing from viewer.",
                        sender=self, color="warning"))

        if wcs_linked:
            self._send_wcs_layers_to_all_viewers()

        self._update_layer_label_default()

        # Clear previous zoom limits because they no longer mean anything.
        for v in self._app._viewer_store.values():
            v._prev_limits = None

    def vue_request_align_by(self, value):
        if self.need_clear_subsets:
            self.show_subset_warning = True
        else:
            self.align_by_selected = value

    def vue_cancel_align_by(self, *args):
        self.show_subset_warning = False

    def _on_subset_change(self, msg):
        self.need_clear_subsets = len(self._app.data_collection.subset_groups) > 0

    def delete_subsets(self):
        """
        Delete all subsets app-wide.  Required before changing ``align_by``.
        """
        # subsets will be deleted on changing link type:
        self._app.delete_subsets()
        self.show_subset_warning = False

    def vue_delete_subsets(self, *args):
        self.delete_subsets()

    def vue_reset_astrowidget_markers(self, *args):
        for viewer in self._app._viewer_store.values():
            viewer.reset_markers()

    def _get_wcs_angles(self, first_loaded_image=None):
        if first_loaded_image is None:
            if self.viewer.selected_obj is None:
                # No viewer selected, return default values
                return 0, 0, 0
            first_loaded_image = self.viewer.selected_obj.first_loaded_data
            if first_loaded_image is None:
                # These won't end up getting used in this case, but we need an actual number
                return 0, 0, 0
        spatial_wcs = get_spatial_wcs(first_loaded_image.coords)
        if spatial_wcs is None:
            return 0, 0, 0
        degn, dege, flip = get_compass_info(
            spatial_wcs, get_spatial_shape(first_loaded_image)
        )[-3:]
        return degn, dege, flip

    def rotation_angle_deg(self, rotation_angle=None):
        if rotation_angle is None:
            rotation_angle = self.rotation_angle

        if rotation_angle is not None:
            if (
                (isinstance(rotation_angle, str) and len(rotation_angle)) or
                isinstance(rotation_angle, (int, float))
            ):
                return float(rotation_angle) * u.deg
        return 0 * u.deg

    def add_orientation(self, rotation_angle=None, east_left=None, label=None,
                        set_on_create=True, wrt_data=None):
        """
        Add new orientation options.

        Parameters
        ----------
        rotation_angle : float, optional
            Desired sky orientation angle in degrees.
            If `None`, the value will follow ``self.rotation_angle``.
            If nothing is set anywhere, it defaults to zero degrees.

        east_left : bool, optional
            Set to `True` if you want N-up E-left or `False` for N-up E-right.
            If `None`, the value will follow ``self.east_left``.

        label : str, optional
            Data label for this new orientation layer.
            If `None`, the value will follow ``self.new_layer_label``.
            When the selected viewer is a cube viewer, the label of the created layer
            carries a ``' (cube)'`` suffix (image and cube viewers use separate layers).

        set_on_create : bool, optional
            If `True`, this new orientation layer will become active
            on creation. Otherwise, it will be created but stay inactive
            in the background.

        wrt_data : str, optional
            Orientation calculations is done with respect to this data WCS.
            If `None`, it grabs the first loaded data in the selected viewer
            (may or may not be visible); If no data is loaded in the viewer,
            nothing will be done.

        """
        self._add_orientation(rotation_angle=rotation_angle, east_left=east_left, label=label,
                              set_on_create=set_on_create, wrt_data=wrt_data)

    def _add_orientation(self, rotation_angle=None, east_left=None, label=None,
                         set_on_create=True, wrt_data=None, from_ui=False):

        if self.align_by_selected != 'WCS':
            raise ValueError("must be aligned by WCS to add orientation options")

        if wrt_data is None:
            # if not specified, use first-loaded image layer as the
            # default rotation:
            if self.viewer.selected_obj is None:
                msg = "Viewer must be selected to add an orientation."
                if from_ui:
                    self.hub.broadcast(SnackbarMessage(msg, color="error",
                                                       timeout=6000, sender=self))
                else:
                    raise ValueError(msg)
                return
            wrt_data = self.viewer.selected_obj.first_loaded_data
            if wrt_data is None:  # Nothing in viewer
                msg = "Viewer must have data loaded to add an orientation."
                if from_ui:
                    self.hub.broadcast(SnackbarMessage(msg, color="error",
                                                       timeout=6000, sender=self))
                else:
                    raise ValueError(msg)
                return

        rotation_angle_deg = self.rotation_angle_deg(rotation_angle)
        if east_left is None:
            east_left = self.east_left
        if label is None:
            label = self.new_layer_label
        # image (2D) and cube (3D) viewers use separate orientation layers
        label = wcs_layer_label_for_ndim(label, wrt_data.ndim)

        # Default rotation is the same orientation as the original reference data:
        degn = self._get_wcs_angles(first_loaded_image=wrt_data)[0]

        if east_left:
            rotation_angle_deg = -degn * u.deg + rotation_angle_deg
        else:
            rotation_angle_deg = (180 - degn) * u.deg - rotation_angle_deg

        ndd = _get_rotated_nddata_from_label(
            app=self.app,
            data_label=wrt_data.label,
            rotation_angle=rotation_angle_deg,
            target_wcs_east_left=east_left,
            target_wcs_north_up=True,
        )

        add_wcs_data_to_app(self.app, ndd, data_label=label)
        self.orientation._update_items()

        # add orientation layer to all viewers:
        for viewer_ref in self._app._viewer_store:
            self._add_data_to_viewer(label, viewer_ref)

        if set_on_create:
            self.rotation_angle = rotation_angle
            self.orientation.selected = label

    def _ensure_layer_icon_exists(self, data_label):
        if (data_label in self._app.data_collection and
                data_label not in self._app.state.layer_icons):
            # ensure layer icon is created for the orientation layer since we bypassed
            # the viewer data menu
            self._app._on_layers_changed(AddDataMessage(self._app.data_collection[data_label],
                                                        viewer=None, sender=self))

    def _add_data_to_viewer(self, data_label, viewer_id):
        viewer = self._app.get_viewer_by_id(viewer_id)
        if not _viewer_accepts_wcs_layer(viewer, self._app.data_collection[data_label]):
            return

        if data_label not in viewer.data_menu.orientation.choices:
            self._app.add_data_to_viewer(viewer_id, data_label)
        self._ensure_layer_icon_exists(data_label)

    def _on_viewer_added(self, msg):
        viewer = self._app.get_viewer_by_id(msg.viewer_id)
        if not viewer_supports_orientation(viewer):
            return
        self._send_wcs_layers_to_all_viewers(viewers_to_update=[msg.viewer_id])

    @observe('viewer_items')
    def _send_wcs_layers_to_all_viewers(self, *args, **kwargs):
        if not hasattr(self, 'viewer') or not getattr(self.app, '_jdaviz_helper', None):
            return

        wcs_only_layers = get_wcs_only_layer_labels(self.app)

        viewers_to_update = _get_orientation_viewers(self._app)
        for viewer in viewers_to_update:
            viewer_dm = viewer.data_menu

            # Get list of data labels currently loaded in the viewer
            viewer_data_labels = viewer_dm.data_labels_loaded

            for wcs_layer in wcs_only_layers:
                if (wcs_layer not in viewer_data_labels and
                        _viewer_accepts_wcs_layer(viewer, self._app.data_collection[wcs_layer])):
                    self._app.add_data_to_viewer(viewer.reference_id, wcs_layer)
            viewer_base_label = default_orientation_label(viewer_orientation_ndim(viewer))
            if (
                self.orientation.selected not in
                    wcs_only_layers and
                    self.align_by_selected == 'WCS' and
                    viewer_base_label in viewer_dm.orientation.choices
            ):
                viewer_dm.orientation.selected = viewer_base_label
        for ndim in (2, 3):
            self._ensure_layer_icon_exists(default_orientation_label(ndim))

    def _on_data_add_to_viewer(self, msg):
        viewer = getattr(msg, 'viewer', None)
        if (self.align_by_selected == 'WCS' and viewer is not None and
                viewer_supports_orientation(viewer) and
                not msg.data.meta.get(_wcs_only_label, False) and
                _data_has_spatial_wcs(msg.data) and
                default_orientation_label(viewer_orientation_ndim(viewer))
                not in self._app.data_collection.labels):
            # first image (or cube) with a spatial WCS shown in a viewer of its kind while
            # already aligned by WCS: create its default orientation layer and link it
            self._link_image_data()

        if self.viewer.selected_obj is None:
            return
        all_wcs_only_layers = all(
            layer.layer.meta.get(_wcs_only_label)
            for layer in self.viewer.selected_obj.layers
            if hasattr(layer.layer, "meta")
        )
        if all_wcs_only_layers and msg.data.meta.get(_wcs_only_label, False):
            # on adding first data layer, reset the limits:
            self.viewer.selected_obj.state.reset_limits()
        if (msg.data.ndim == 3 and not msg.data.meta.get(_wcs_only_label, False) and
                msg.viewer is not None and viewer_orientation_ndim(msg.viewer) == 2):
            # cubes are only supported in cube viewers, not in (2D) image viewers
            self.cube_is_loaded = True

    def vue_add_orientation(self, *args, **kwargs):
        self._add_orientation(set_on_create=True, from_ui=True)

    def set_orientation_for_viewer(self, orientation, viewer_id):
        if self._refdata_change_available:
            self._app._change_reference_data(
                orientation, viewer_id=viewer_id
            )
            viewer_item = self._app._viewer_item_by_id(viewer_id)
            if viewer_item is not None and viewer_item['reference_data_label'] != orientation:
                viewer_item['reference_data_label'] = orientation

    @observe('orientation_layer_selected')
    def _change_reference_data(self, *args, **kwargs):
        self.set_orientation_for_viewer(self.orientation.selected, self.viewer.selected)

    def _on_refdata_change(self, msg):

        if hasattr(self, 'viewer'):
            ref_data = self.ref_data
            viewer = self.viewer.selected_obj

            if viewer is None:
                return

            # don't select until reference data are available:
            if ref_data is not None:
                align_by = viewer.get_alignment_method(ref_data.label)
                if align_by != 'self':
                    self.align_by_selected = align_by_msg_to_trait[align_by]
            elif not len(viewer.data()):
                self.align_by_selected = align_by_msg_to_trait['pixels']

            if msg.data.label not in self.orientation.choices:
                return

            if msg.viewer_id == self.viewer.selected:
                self.orientation.selected = msg.data.label

            # we never want to highlight subsets of pixels within WCS-only layers,
            # so if this layer is an ImageSubsetLayerState on a WCS-only layer,
            # ensure that it is never visible:
            for layer in viewer.state.layers:
                if (
                    isinstance(layer.layer, ImageSubsetLayerState) and
                    layer.layer.data.meta.get("_WCS_ONLY", False)
                ):
                    layer.visible = False

    @property
    def ref_data(self):
        if not hasattr(self, 'viewer'):
            return None
        viewer = self._app.get_viewer(self.viewer.selected)
        if viewer is None or not hasattr(viewer, 'state'):
            return None
        return viewer.state.reference_data

    @property
    def _refdata_change_available(self):
        viewer = self._app.get_viewer(self.viewer.selected)
        if viewer is None:
            return False
        selected_layer = [lyr.layer for lyr in viewer.layers
                          if lyr.layer.label == self.orientation.selected]
        if len(selected_layer):
            is_subset = isinstance(selected_layer[0], (Subset, GroupedSubset))
        else:
            is_subset = False
        return (
            len(self.orientation.selected) and
            len(self.viewer.selected) and
            not is_subset
        )

    @observe('viewer_selected')
    def _on_viewer_change(self, msg={}):
        # don't update choices until viewer is available:
        ref_data = self.ref_data
        if hasattr(self, 'viewer') and ref_data is not None:
            if ref_data.label in self.orientation.choices:
                self.orientation.selected = ref_data.label

    def _set_north_up_east_left(self, label="North-up, East-left", set_as_orientation=False,
                                from_ui=False):
        label = wcs_layer_label_for_ndim(label, self._selected_viewer_ndim)
        if label not in self.orientation.choices:
            degn = self._get_wcs_angles()[-3]
            self._add_orientation(rotation_angle=degn, east_left=True,
                                  label=label, set_on_create=set_as_orientation,
                                  from_ui=from_ui)
        elif set_as_orientation:
            self.orientation.selected = label

    def set_north_up_east_left(self, label="North-up, East-left"):
        """
        Set (and create if necessary) the rotation angle and flip to achieve North up
        and East left according to the reference image WCS.

        Parameters
        ----------
        label : str
            Data label for the orientation layer.  If already exists, will be set as the
            current orientation layer according to ``set_as_orientation``.  Otherwise,
            a new layer will be created with this label.  When the selected viewer is a
            cube viewer, the label carries a ``' (cube)'`` suffix.
        """
        self._set_north_up_east_left(label=label, set_as_orientation=True)

    def _set_north_up_east_right(self, label="North-up, East-right", set_as_orientation=False,
                                 from_ui=False):
        label = wcs_layer_label_for_ndim(label, self._selected_viewer_ndim)
        if label not in self.orientation.choices:
            degn = self._get_wcs_angles()[-3]
            self._add_orientation(rotation_angle=180 - degn, east_left=False,
                                  label=label, set_on_create=set_as_orientation,
                                  from_ui=from_ui)
        elif set_as_orientation:
            self.orientation.selected = label

    def set_north_up_east_right(self, label="North-up, East-right"):
        """
        Set (and create, if necessary) the rotation angle and flip to achieve North up
        and East right according to the reference image WCS.

        Parameters
        ----------
        label : str
            Data label for the orientation layer.  If already exists, will be set as the
            current orientation layer according to ``set_as_orientation``.  Otherwise,
            a new layer will be created with this label.  When the selected viewer is a
            cube viewer, the label carries a ``' (cube)'`` suffix.
        """
        self._set_north_up_east_right(label=label, set_as_orientation=True)

    def vue_select_north_up_east_left(self, *args, **kwargs):
        self._set_north_up_east_left(set_as_orientation=True, from_ui=True)

    def vue_select_north_up_east_right(self, *args, **kwargs):
        self._set_north_up_east_right(set_as_orientation=True, from_ui=True)

    def vue_select_default_orientation(self, *args, **kwargs):
        self.orientation.selected = default_orientation_label(self._selected_viewer_ndim)

    @observe('east_left', 'rotation_angle')
    def _update_layer_label_default(self, event={}):
        self.new_layer_label_default = (
            f'CCW {self.rotation_angle_deg():.2f} ' +
            ('(E-left)' if self.east_left else '(E-right)')
        )


def _get_orientation_viewers(app, ndim=None):
    """All viewers that support WCS alignment/rotation (2D image and 3D cube viewers),
    optionally restricted to those displaying data of dimensionality ``ndim``."""
    return [viewer for viewer in app._viewer_store.values()
            if viewer_supports_orientation(viewer) and
            (ndim is None or viewer_orientation_ndim(viewer) == ndim)]


def _viewer_accepts_wcs_layer(viewer, data):
    """Whether a WCS-only orientation layer ``data`` can serve as reference data for
    ``viewer``: 2D layers belong in image viewers and 3D layers in cube viewers."""
    return (viewer_supports_orientation(viewer) and
            viewer_orientation_ndim(viewer) == data.ndim)


def _data_has_spatial_wcs(data):
    return get_spatial_wcs(getattr(data, 'coords', None)) is not None


def wcs_layer_label_for_ndim(label, ndim):
    """Data label of the WCS-only orientation layer ``label`` for data of dimensionality
    ``ndim``.

    Image (2D) and cube (3D) viewers are aligned independently and therefore use separate
    orientation layers: the layers used by cube viewers carry a ``' (cube)'`` suffix.
    """
    if ndim == 3 and not label.endswith(cube_wcs_layer_suffix):
        return label + cube_wcs_layer_suffix
    return label


def default_orientation_label(ndim):
    """Label of the default orientation layer for image (``ndim=2``) or cube (``ndim=3``)
    viewers."""
    return wcs_layer_label_for_ndim(base_wcs_layer_label, ndim)


def add_wcs_data_to_app(app, data, data_label=None):
    if data.data.ndim == 3:
        # 3D WCS-only layers (for cube viewers) bypass the importers: they must not
        # be treated as science cubes (unit conversion, auto-extraction, etc.)
        glue_data = Data(label=data_label, coords=data.wcs)
        glue_data.meta.update(data.meta)
        # glue has a data translator for NDDataArray (but not for plain NDData), which is
        # needed by anything calling ``helper.get_data`` on this layer
        glue_data.meta['_native_data_cls'] = NDDataArray
        glue_data.add_component(component=Component.autotyped(data.data, units=''),
                                label='DATA')
        app.add_data(glue_data, data_label=data_label)
    else:
        app._jdaviz_helper.load(data, format='Image',
                                data_label=data_label, viewer=[])
    # TODO: refactor logic to avoid having to send an AddDataMessage just to update icons
    # ensure that icons are updated by forcing a call to app._on_layers_changed
    viewers = (_get_orientation_viewers(app, ndim=data.data.ndim) or
               _get_orientation_viewers(app))
    app.hub.broadcast(AddDataMessage(data=app.data_collection[data_label],
                                     viewer=viewers[0], viewer_id=viewers[0].reference,
                                     sender=app))


def link_image_data(app, align_by='pixels', wcs_fallback_scheme=None, wcs_fast_approximation=True,
                    error_on_fail=False):
    """(Re)link loaded data in Imviz with the desired link type.

    Images (shown in 2D image viewers) and spectral cubes (shown in 3D cube viewers)
    are aligned independently: each kind has its own reference data and, when aligned
    by WCS, its own default orientation layer (see `default_orientation_label`).

    .. note::

        Any markers added in Imviz will need to be removed manually before changing linking type.
        You can add back the markers using
        :meth:`~jdaviz.core.astrowidgets_api.AstrowidgetsImageViewerMixin.add_markers`
        for the relevant viewer(s).

    Parameters
    ----------
    app : `~jdaviz.app.PrivateApplication`
        Application associated with Imviz, e.g., ``imviz._app``.

    align_by : {'pixels', 'wcs'}
        Choose to link by pixels or WCS.

    wcs_fallback_scheme : {None, 'pixels'}
        If WCS linking failed, choose to fall back to linking by pixels or not at all.
        This is only used when ``align_by='wcs'``.
        Choosing `None` may result in some Imviz functionality not working properly.

    wcs_fast_approximation : bool
        Use an affine transform to represent the offset between images if possible
        (requires that the approximation is accurate to within 1 pixel with the
        full WCS transformations). If approximation fails, it will automatically
        fall back to full WCS transformation. This is only used when ``align_by='wcs'``.
        Affine approximation is much more performant at the cost of accuracy.

    error_on_fail : bool
        If `True`, any failure in linking will raise an exception.
        If `False`, warnings will be emitted as snackbar messages.
        When only warnings are emitted and no links are assigned,
        some Imviz functionality may not work properly.

    Raises
    ------
    ValueError
        Invalid inputs or reference data.

    """
    if len(app.data_collection) <= 1 and align_by != 'wcs':  # No need to link, we are done.
        return

    if align_by not in ('pixels', 'wcs'):  # pragma: no cover
        raise ValueError(f"align_by must be 'pixels' or 'wcs', got {align_by}")
    if align_by == 'wcs' and wcs_fallback_scheme not in (None, 'pixels'):  # pragma: no cover
        raise ValueError("wcs_fallback_scheme must be None or 'pixels', "
                         f"got {wcs_fallback_scheme}")
    if align_by == 'wcs':
        at_least_one_data_have_wcs = len([
            hasattr(d, 'coords') and isinstance(d.coords, BaseHighLevelWCS)
            for d in app.data_collection
        ]) > 0
        if not at_least_one_data_have_wcs:  # pragma: no cover
            if wcs_fallback_scheme is None:
                if error_on_fail:
                    raise ValueError("align_by can only be 'wcs' when wcs_fallback_scheme "
                                     "is 'None' if at least one image has a valid WCS.")
                else:
                    return
            else:
                # fall back on pixel linking
                align_by = 'pixels'

    old_align_by = getattr(app, '_align_by', None)

    orientation_viewers = _get_orientation_viewers(app)
    if not len(orientation_viewers):
        return

    relink_all = not (align_by == old_align_by and
                      (align_by == "pixels" or
                       wcs_fast_approximation == app._wcs_fast_approximation))
    if relink_all:  # pragma: no cover
        # Everything has to be relinked.
        for viewer in orientation_viewers:
            if len(getattr(viewer, '_marktags', [])):
                raise ValueError(f"cannot change align_by (from '{app._align_by}' to "
                                 f"'{align_by}') when markers are present. "
                                 f" Clear markers with viewer.reset_markers() first")

    # set internal tracking of align_by before changing reference data for anything that is
    # subscribed to a change in reference data
    app._align_by = align_by
    app._wcs_fast_approximation = wcs_fast_approximation

    # images (2D) and cubes (3D) are aligned independently, each to their own reference data
    for ndim in (2, 3):
        viewers = [viewer for viewer in orientation_viewers
                   if viewer_orientation_ndim(viewer) == ndim]
        if not len(viewers):
            continue

        refdata = _set_reference_data_for_ndim(app, ndim, viewers, align_by, old_align_by)
        # when aligning by WCS but no data of this kind has a spatial WCS, the viewers of
        # this kind stay aligned by pixels
        wcs_linked = align_by == 'wcs' and refdata is not None and is_wcs_only(refdata)

        if refdata is not None:
            if ndim == 2:
                _link_images_to_reference(app, refdata, align_by if wcs_linked else 'pixels',
                                          relink_all=relink_all,
                                          wcs_fallback_scheme=wcs_fallback_scheme,
                                          wcs_fast_approximation=wcs_fast_approximation,
                                          error_on_fail=error_on_fail)
            else:
                _link_cubes_to_reference(app, refdata, align_by if wcs_linked else 'pixels',
                                         relink_all=relink_all,
                                         wcs_fast_approximation=wcs_fast_approximation,
                                         error_on_fail=error_on_fail)

        for viewer in viewers:
            # viewer-state needs to know link type for reset_limits behavior
            viewer.state.linked_by_wcs = wcs_linked
            # also need to store a copy in the viewer item for the data dropdown to access
            viewer_item = app._get_viewer_item(viewer.reference)

            viewer_refdata = refdata if wcs_linked else viewer.state.reference_data
            viewer_item['reference_data_label'] = getattr(viewer_refdata, 'label', None)
            viewer_item['linked_by_wcs'] = wcs_linked

            # if changing from one link type to another, reset the limits:
            if align_by != old_align_by:
                viewer.state.reset_limits()


def _set_reference_data_for_ndim(app, ndim, viewers, align_by, old_align_by):
    """Determine the reference data for the ``ndim``-dimensional orientation ``viewers``
    (creating the default orientation layer when aligning by WCS, if needed) and set it as
    reference data in those viewers.

    Returns the reference data, or `None` if there is no suitable data of this kind.
    """
    dc = app.data_collection

    if align_by == 'wcs':
        # Always the default orientation (unless the viewer already uses another
        # orientation layer).
        label = default_orientation_label(ndim)
        if label not in dc.labels:
            wrt_data = viewers[0].first_loaded_data
            if wrt_data is None or not _data_has_spatial_wcs(wrt_data):
                wrt_data = next((d for d in dc if d.ndim == ndim and not is_wcs_only(d)
                                 and _data_has_spatial_wcs(d)), None)
            if wrt_data is None:
                return None
            degn = get_compass_info(get_spatial_wcs(wrt_data.coords),
                                    get_spatial_shape(wrt_data))[-3]
            # Default rotation is the same orientation as the original reference data:
            ndd = _get_rotated_nddata_from_label(app, wrt_data.label, -degn * u.deg)
            add_wcs_data_to_app(app, ndd, data_label=label)

        for viewer in viewers:
            if not is_wcs_only(viewer.state.reference_data):
                app._change_reference_data(label, viewer_id=viewer.reference)
        return dc[label]

    # pixels: the first loaded real data is the reference
    refdata = viewers[0].state.reference_data if old_align_by != 'wcs' else None
    if refdata is None or is_wcs_only(refdata):
        refdata = viewers[0].first_loaded_data
    if refdata is None:  # No data in viewer, just use first in collection
        refdata = next((d for d in dc if d.ndim == ndim and not is_wcs_only(d)), None)
    if refdata is None:
        return None

    if old_align_by == 'wcs':
        # wcs -> pixels: images share the same (pixel-linked) reference data, whereas each
        # cube viewer falls back to its own first-loaded cube (cubes are not pixel-linked)
        for viewer in viewers:
            viewer_refdata = refdata if ndim == 2 else (viewer.first_loaded_data or refdata)
            app._change_reference_data(viewer_refdata.label, viewer_id=viewer.reference)
    return refdata


def _link_images_to_reference(app, refdata, align_by, relink_all=False,
                              wcs_fallback_scheme=None, wcs_fast_approximation=True,
                              error_on_fail=False):
    """Link all 2D images (and source catalogs) to the 2D reference data ``refdata``
    by pixels or by WCS."""
    dc = app.data_collection
    iref = dc.index(refdata)

    # In WCS linking, changing orientation layer is done within Orientation plugin,
    # so here we assume viewer.state.reference_data is already the desired
    # orientation by the time this function is called.
    #
    # In pixels linking, Affine approximation does not matter.
    #
    # data1 = reference, data2 = actual data
    data_already_linked = []
    if not relink_all:
        # We are only here to link new data with existing configuration,
        # so no need to relink existing data.
        for link in dc.external_links:
            if hasattr(link, 'data2'):
                data_already_linked.append(link.data2)
            if hasattr(link, 'comp_from'):  # for Source Catalogs, which are linked by ComponentLink
                data_already_linked.append(link.comp_from.data)

    links_list = []
    ids0 = refdata.pixel_component_ids
    ndim_range = range(2)  # We only support 2D
    # data for which new links are created here; existing links between
    # only unmanaged data (e.g. cubes) are preserved on a full relink
    relinked_data = {refdata}

    for i, data in enumerate(dc):

        # Do not link with self or existing links.
        if i == iref or data in data_already_linked:
            continue

        # Special handling of Source Catalogs: only link RA/Dec to reference WCS,
        # and use ComponentLink instead of WCSLink because Catalogs do not
        # have coords (wcs) attribute.
        if data.meta.get('_importer') == 'SourceCatalogImporter':

            comp_labels = [str(x) for x in data.component_ids()]

            if align_by == 'wcs':
                ra_col = data.meta.get('_jdaviz_loader_ra_col')
                dec_col = data.meta.get('_jdaviz_loader_dec_col')
                if ra_col in comp_labels and dec_col in comp_labels:
                    ref_labels = [str(x) for x in refdata.component_ids()]
                    try:  # default orientation will have components named 'Lat' and 'Lon'
                        ref_ra = refdata.components[ref_labels.index('Lon')]
                        ref_dec = refdata.components[ref_labels.index('Lat')]
                    except ValueError:  # image data will have these components named differently
                        ref_ra = refdata.components[ref_labels.index('Right Ascension')]
                        ref_dec = refdata.components[ref_labels.index('Declination')]

                    cat_ra = data.components[comp_labels.index(ra_col)]
                    cat_dec = data.components[comp_labels.index(dec_col)]

                    links_list += [ComponentLink([ref_ra], cat_ra),
                                   ComponentLink([ref_dec], cat_dec)]
                    relinked_data.add(data)

                    continue

            elif align_by == 'pixels':
                x_col = data.meta.get('_jdaviz_loader_x_col')
                y_col = data.meta.get('_jdaviz_loader_y_col')
                if x_col in comp_labels and y_col in comp_labels:
                    # Image components should always be called 'Pixel Axis 1 [x]'
                    # and 'Pixel Axis 0 [y]' If an error ever arises from trying
                    # to access these directly, generalize it, but this should be safe.
                    ref_labels = [str(x) for x in refdata.component_ids()]
                    ref_x = refdata.components[ref_labels.index('Pixel Axis 1 [x]')]
                    ref_y = refdata.components[ref_labels.index('Pixel Axis 0 [y]')]

                    # source catalogs will always have X/Y components with
                    # these exact labels, so this is safe to do with exact labels
                    cat_x = data.components[comp_labels.index(x_col)]
                    cat_y = data.components[comp_labels.index(y_col)]

                    links_list += [ComponentLink([ref_x], cat_x),
                                   ComponentLink([ref_y], cat_y)]
                    relinked_data.add(data)

                    continue

        else:
            # 1. We are not touching any existing Subsets or Table. They keep their own links.
            # 2. We are not touching fake WCS layers in pixel linking.
            # 3. We are not touching data without WCS in WCS linking.
            # 4. We are not touching 2D spectra, which are not spatially aligned with images.
            # 5. We are not touching cubes, which are linked to their own 3D reference.
            if ((not layer_is_2d(data)) or layer_is_2d_spectrum(data) or
                    (align_by == "pixels" and data.meta.get(_wcs_only_label)) or
                    (align_by == "wcs" and not hasattr(data.coords, 'pixel_to_world'))):
                continue

            ids1 = data.pixel_component_ids
            new_links = []
            try:
                if align_by == 'pixels':
                    new_links = [LinkSame(ids0[i], ids1[i]) for i in ndim_range]
                else:  # wcs
                    wcslink = WCSLink(data1=refdata, data2=data, cids1=ids0, cids2=ids1)
                    if wcs_fast_approximation:
                        try:
                            new_links = [wcslink.as_affine_link()]
                        except NoAffineApproximation:  # pragma: no cover
                            new_links = [wcslink]
                    else:
                        new_links = [wcslink]
            except Exception as e:  # pragma: no cover
                if align_by == 'wcs' and wcs_fallback_scheme == 'pixels':
                    try:
                        new_links = [LinkSame(ids0[i], ids1[i]) for i in ndim_range]
                    except Exception as e:  # pragma: no cover
                        if error_on_fail:
                            raise
                        else:
                            app.hub.broadcast(SnackbarMessage(
                                f"Error linking '{data.label}' to '{refdata.label}': "
                                f"{repr(e)}", color="warning", timeout=8000,
                                sender=app, traceback=e))
                            continue
                else:  # pragma: no cover
                    if error_on_fail:
                        raise
                    else:
                        app.hub.broadcast(SnackbarMessage(
                            f"Error linking '{data.label}' to '{refdata.label}': "
                            f"{repr(e)}", color="warning", timeout=8000, sender=app))
                        continue
            links_list += new_links
            relinked_data.add(data)

    if align_by == 'pixels':
        # links to/between the (hidden) 2D orientation layers are meaningless when aligned
        # by pixels, drop them on a full relink (they are recreated when aligning by WCS)
        relinked_data |= {d for d in dc if layer_is_2d(d) and is_wcs_only(d)}

    if len(links_list) > 0 or relink_all:
        with dc.delay_link_manager_update():
            if len(data_already_linked):
                dc.add_link(links_list)  # Add to existing
            else:
                # set_links replaces all links in the data collection, so existing links
                # not managed here must be preserved explicitly: links between data not
                # relinked here (e.g. a cube and its extracted spectrum) as well as links
                # of images/catalogs to other kinds of data (e.g. a moment map to its
                # cube, created by component-type linking)
                managed = {d for d in dc
                           if (layer_is_2d(d) and not layer_is_2d_spectrum(d)) or
                           d.meta.get('_importer') == 'SourceCatalogImporter'}
                for link in dc.external_links:
                    if hasattr(link, 'data1'):  # LinkCollection (LinkSame, WCSLink, ...)
                        link_data = {link.data1, link.data2}
                    else:  # plain ComponentLink
                        link_data = ({cid.parent for cid in link.get_from_ids()} |
                                     {link.get_to_id().parent})
                    if not (link_data & relinked_data) or (link_data - managed):
                        links_list.append(link)
                dc.set_links(links_list)  # Redo all links

        app.hub.broadcast(SnackbarMessage(
            'Images successfully relinked', color='success', timeout=8000, sender=app))


class CubeWCSLink(MultiLink):
    """Link the pixel axes of two 3D datasets (a cube and its WCS-only orientation layer)
    through their APE 14 WCS.

    This is the 3D counterpart of glue's ``WCSLink`` but uses the low-level WCS API with
    explicit unit conversion between the world axes (matched by physical type), rather
    than ``astropy.wcs.utils.pixel_to_pixel``, which requires both WCS to return identical
    high-level world objects (a FITS WCS yields a `~astropy.units.Quantity` for its
    spectral axis whereas a GWCS yields a `~astropy.coordinates.SpectralCoord`).
    """

    def __init__(self, data1, data2):
        self.data1 = data1
        self.data2 = data2
        self._wcs1 = data1.coords
        self._wcs2 = data2.coords
        self._to2 = self._world_axis_mapping(self._wcs1, self._wcs2)
        self._to1 = self._world_axis_mapping(self._wcs2, self._wcs1)
        # pixel component ids are in array order, the WCS pixel axes in the reverse order
        super().__init__(data1.pixel_component_ids[::-1], data2.pixel_component_ids[::-1],
                         forwards=self.forwards, backwards=self.backwards)

    @staticmethod
    def _is_spectral(physical_type):
        return (physical_type or '').startswith(('em.', 'spect.'))

    @classmethod
    def _world_axis_mapping(cls, wcs_from, wcs_to):
        """For each world axis of ``wcs_from``: the index of the matching world axis of
        ``wcs_to`` and the function converting values between their units."""
        types_from = list(wcs_from.world_axis_physical_types)
        types_to = list(wcs_to.world_axis_physical_types)
        mapping = []
        for i, physical_type in enumerate(types_from):
            if physical_type in types_to:
                j = types_to.index(physical_type)
            elif cls._is_spectral(physical_type):
                j = next(j for j, t in enumerate(types_to) if cls._is_spectral(t))
            else:
                raise ValueError(f"no world axis matching '{physical_type}' found")
            unit_from = u.Unit(wcs_from.world_axis_units[i] or '')
            unit_to = u.Unit(wcs_to.world_axis_units[j] or '')
            if unit_from == unit_to:
                mapping.append((j, None))
            else:
                mapping.append((j, lambda values, unit_from=unit_from, unit_to=unit_to:
                                (values * unit_from).to_value(unit_to, u.spectral())))
        return mapping

    @staticmethod
    def _transform(wcs_from, wcs_to, mapping, *pixel):
        world_from = wcs_from.pixel_to_world_values(*pixel)
        world_to = [None] * wcs_to.world_n_dim
        for values, (j, convert) in zip(world_from, mapping):
            world_to[j] = values if convert is None else convert(values)
        return tuple(wcs_to.world_to_pixel_values(*world_to))

    def forwards(self, *pixel1):
        return self._transform(self._wcs1, self._wcs2, self._to2, *pixel1)

    def backwards(self, *pixel2):
        return self._transform(self._wcs2, self._wcs1, self._to1, *pixel2)


def _cube_affine_link(wcslink, n_samples=1000, tolerance=1):
    """Approximate a 3D `WCSLink` between a cube and its WCS-only reference layer by an
    affine transformation (the 3D equivalent of ``WCSLink.as_affine_link``, which only
    supports 2D links).

    Evaluating the full WCS transformation of a cube on every redraw is slow (in
    particular for GWCS), whereas the mapping between the distortion-free reference layer
    and a cube is affine to well within a pixel whenever the cube has no distortion and
    its spectral axis is linearly related to the one of the reference layer.

    Raises
    ------
    NoAffineApproximation
        The deviation of the approximation exceeds ``tolerance`` pixels.
    """
    rng = np.random.default_rng(0)
    pixel1 = [rng.uniform(-0.5, wcslink.data1.shape[cid.axis] - 0.5, n_samples)
              for cid in wcslink.cids1]
    pixel2 = wcslink.forwards(*pixel1)
    keep = np.all(np.isfinite(pixel1 + list(pixel2)), axis=0)
    if not np.any(keep):
        raise NoAffineApproximation("no overlap between the cube and its reference layer")
    pixel1 = np.array([p[keep] for p in pixel1]).T
    pixel2 = np.array([p[keep] for p in pixel2]).T

    design = np.hstack([pixel1, np.ones((len(pixel1), 1))])
    coeffs = np.linalg.lstsq(design, pixel2, rcond=None)[0]  # (4, 3)
    deviation = np.linalg.norm(design @ coeffs - pixel2, axis=1).max()
    if deviation > tolerance:
        raise NoAffineApproximation(f"could not find a good affine approximation "
                                    f"(max deviation {deviation:.2f} pixels)")

    matrix = np.vstack([coeffs.T, [0, 0, 0, 1]])
    return AffineLink(data1=wcslink.data1, data2=wcslink.data2,
                      cids1=wcslink.cids1, cids2=wcslink.cids2, matrix=matrix)


def _link_cubes_to_reference(app, refdata, align_by, relink_all=False,
                             wcs_fast_approximation=True, error_on_fail=False):
    """Link all 3D data with a spatial WCS (cubes as well as 3D WCS-only orientation
    layers) to the 3D reference data by WCS, or remove those links when aligning by pixels.

    Unlike images, cubes are never pixel-linked here (their spectral links to e.g. extracted
    spectra are handled by component-type linking and must be preserved), so these links are
    added/removed individually rather than through ``DataCollection.set_links``.
    """
    dc = app.data_collection
    wcs_only_labels = get_wcs_only_layer_labels(app)

    def is_cube_orientation_link(link):
        data1, data2 = getattr(link, 'data1', None), getattr(link, 'data2', None)
        if data1 is None or data2 is None:
            return False
        return (data1.ndim == 3 and data2.ndim == 3 and
                (data1.label in wcs_only_labels or data2.label in wcs_only_labels))

    existing_links = [link for link in dc.external_links if is_cube_orientation_link(link)]

    if align_by != 'wcs':
        if len(existing_links):
            dc.remove_link(existing_links)
        return

    new_links = []
    stale_links = []
    for data in dc:
        if data is refdata or not layer_is_3d(data) or not _data_has_spatial_wcs(data):
            continue
        links_to_ref = [link for link in existing_links
                        if {link.data1, link.data2} == {refdata, data}]
        if len(links_to_ref) and not relink_all:
            continue
        stale_links += links_to_ref
        try:
            wcslink = CubeWCSLink(refdata, data)
            if wcs_fast_approximation:
                try:
                    wcslink = _cube_affine_link(wcslink)
                except NoAffineApproximation:
                    pass
            new_links.append(wcslink)
        except Exception as e:  # pragma: no cover
            if error_on_fail:
                raise
            app.hub.broadcast(SnackbarMessage(
                f"Error linking '{data.label}' to '{refdata.label}': "
                f"{repr(e)}", color="warning", timeout=8000, sender=app))

    if len(stale_links) or len(new_links):
        with dc.delay_link_manager_update():
            if len(stale_links):
                dc.remove_link(stale_links)
            if len(new_links):
                dc.add_link(new_links)
