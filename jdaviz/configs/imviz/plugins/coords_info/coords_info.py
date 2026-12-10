import math
import numpy as np
from traitlets import Bool, Unicode, observe

from astropy import units as u
from astropy.wcs.utils import pixel_to_pixel
from bqplot import LinearScale
from glue.core import BaseData
from glue_jupyter.bqplot.image.layer_artist import BqplotImageSubsetLayerArtist

from jdaviz.configs.cubeviz.plugins.viewers import CubevizImageView
from jdaviz.configs.imviz.plugins.viewers import ImvizImageView
from jdaviz.configs.mosviz.plugins.viewers import (MosvizImageView,
                                                   MosvizProfile2DView)
from jdaviz.configs.rampviz.plugins.viewers import RampvizImageView, RampvizProfileView
from jdaviz.configs.specviz.plugins.viewers import Spectrum1DViewer, Spectrum2DViewer
from jdaviz.core.events import ViewerAddedMessage, ViewerRenamedMessage, GlobalDisplayUnitChanged
from jdaviz.core.helpers import data_has_valid_wcs
from jdaviz.core.marks import PluginScatter, PluginLine
from jdaviz.core.registries import tool_registry
from jdaviz.core.template_mixin import TemplateMixin, DatasetSelectMixin
from jdaviz.core.unit_conversion_utils import (all_flux_unit_conversion_equivs,
                                               is_unit_per_solid_angle,
                                               flux_unit_conversion,
                                               spectral_unit_conversion,
                                               is_physical_flux_unit,
                                               unit_is_from_moment_map)
from jdaviz.utils import _wcs_only_label, get_spatial_wcs

__all__ = ['CoordsInfo']


@tool_registry('g-coords-info')
class CoordsInfo(TemplateMixin, DatasetSelectMixin):
    template_file = __file__, "coords_info.vue"

    _supported_viewer_classes = (Spectrum1DViewer,
                                 Spectrum2DViewer,
                                 ImvizImageView,
                                 CubevizImageView,
                                 RampvizImageView,
                                 RampvizProfileView,
                                 MosvizImageView,
                                 MosvizProfile2DView)

    _viewer_classes_with_marker = (Spectrum1DViewer, Spectrum2DViewer,
                                   RampvizProfileView, MosvizProfile2DView,
                                   ImvizImageView)

    # Downstream configs may register custom viewer update handlers at import time.
    # Keys are viewer classes; values are callables with signature
    # (coords_info_instance, viewer, x, y, mouseevent=True).
    _viewer_update_handlers = {}

    @classmethod
    def register_viewer_class(cls, viewer_cls, with_marker=False):
        """Register a new viewer class to receive mouseover callbacks.

        Parameters
        ----------
        viewer_cls : type
            The viewer class to register.
        with_marker : bool
            If True, a scatter marker will be created for this viewer type
            so the cursor snapping indicator is displayed.
        """
        if viewer_cls not in cls._supported_viewer_classes:
            cls._supported_viewer_classes = cls._supported_viewer_classes + (viewer_cls,)
        if with_marker and viewer_cls not in cls._viewer_classes_with_marker:
            cls._viewer_classes_with_marker = cls._viewer_classes_with_marker + (viewer_cls,)

    @classmethod
    def register_viewer_update_handler(cls, viewer_cls, handler):
        """Register a handler called from ``update_display`` for a custom viewer type.

        The handler must have the signature
        ``handler(coords_info, viewer, x, y, mouseevent=True)``.
        """
        cls._viewer_update_handlers = {**cls._viewer_update_handlers, viewer_cls: handler}

    dataset_icon = Unicode("").tag(
        sync=True
    )  # option for layer (auto, none, or specific layer)
    icon = Unicode("").tag(sync=True)  # currently exposed layer

    focus = Bool(False).tag(sync=True)  # floating mode when in focus mode

    row1a_title = Unicode("").tag(sync=True)
    row1a_text = Unicode("").tag(sync=True)
    row1b_title = Unicode("").tag(sync=True)
    row1b_text = Unicode("").tag(sync=True)
    row1_unreliable = Bool(False).tag(sync=True)

    row2_title = Unicode("").tag(sync=True)
    row2_text = Unicode("").tag(sync=True)
    row2_unreliable = Bool(False).tag(sync=True)

    row3_title = Unicode("").tag(sync=True)
    row3_text = Unicode("").tag(sync=True)
    row3_unreliable = Bool(False).tag(sync=True)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._marks = {}
        self._dict = {}  # dictionary representation of current mouseover info
        self._spectral_axis_index = 2  # Needed for cube data
        self._x, self._y = None, None  # latest known cursor positions
        self.image_unit = None

        # subscribe/unsubscribe to mouse events across all existing viewers
        for viewer in self._app._viewer_store.values():
            if isinstance(viewer, self._supported_viewer_classes):
                self._create_viewer_callbacks(viewer)

        self.dataset._manual_options = ['auto', 'none']

        self.dataset.filters = ['layer_in_viewers', 'is_not_wcs_only', 'layer_is_not_dq']

        # subscribe to mouse events on any new viewers
        self.hub.subscribe(self, ViewerAddedMessage, handler=self._on_viewer_added)
        # keep marks dict in sync when a viewer is renamed
        self.hub.subscribe(self, ViewerRenamedMessage, handler=self._viewer_renamed)

        # compact mode when any viewer is in focus
        self._app.state.add_callback('focus_viewer',
                                     self._focus_viewer_changed)
        self._focus_viewer_changed()
        if self.config in ("cubeviz", 'deconfigged'):
            self.hub.subscribe(
                self, GlobalDisplayUnitChanged, handler=self._on_global_display_unit_changed
            )

    def _focus_viewer_changed(self, *args):
        self.focus = self._app.state.focus_viewer != ''

    def _create_marks_for_viewer(self, viewer, id=None):
        if id is None:
            id = viewer.reference_id
        if id in self._marks:
            return
        if isinstance(viewer, Spectrum2DViewer):
            self._marks[id] = PluginLine(viewer,
                                         x=[0, 0], y=[0, 1],
                                         scales={'x': viewer.scales['x'],
                                                 'y': LinearScale(min=0, max=1)},
                                         visible=False)
        else:
            self._marks[id] = PluginScatter(viewer,
                                            marker='rectangle', stroke_width=1,
                                            visible=False)
        if isinstance(viewer, Spectrum1DViewer):
            matched_id = f"{id}:matched"
            self._marks[matched_id] = PluginLine(viewer,
                                                 x=[0, 0], y=[0, 1],
                                                 scales={'x': viewer.scales['x'],
                                                         'y': LinearScale(min=0, max=1)},
                                                 visible=False)
            viewer.figure.marks = viewer.figure.marks + [self._marks[matched_id]]

        viewer.figure.marks = viewer.figure.marks + [self._marks[id]]

    def _create_viewer_callbacks(self, viewer):
        if isinstance(viewer, self._supported_viewer_classes):
            if isinstance(viewer, self._viewer_classes_with_marker):
                self._create_marks_for_viewer(viewer)
            callback = self._viewer_callback(viewer, self._viewer_mouse_event)
            viewer.add_event_callback(callback, events=['mousemove', 'mouseleave', 'mouseenter'])

            viewer.state.add_callback('layers', lambda msg: self._layers_changed(viewer))

    def _on_viewer_added(self, msg):
        self._create_viewer_callbacks(self._app.get_viewer_by_id(msg.viewer_id))

    def _viewer_renamed(self, msg):
        if msg.old_viewer_ref in self._marks:
            self._marks[msg.new_viewer_ref] = self._marks.pop(msg.old_viewer_ref)

    def _on_global_display_unit_changed(self, msg):

        # all cubes are converted to surface brightness so we just need to
        # listen to SB for cubeviz unit changes
        if msg.axis == "sb":
            self.image_unit = u.Unit(msg.unit)

    @property
    def marks(self):
        """
        Access the marks created by this plugin.
        """
        if self._marks:
            # TODO: replace with cache property?
            return self._marks

        # create marks for each of the spectral viewers (will need a listener event to create marks
        # for new viewers if dynamic creation of spectral viewers is ever supported)
        for id, viewer in self._app._viewer_store.items():
            if isinstance(viewer, self._viewer_classes_with_marker):
                self._create_marks_for_viewer(viewer, id)
        return self._marks

    @property
    def _matched_markers(self):
        if self._app.config == 'specviz2d':
            return {'specviz2d-0': ['specviz2d-1:matched'],
                    'specviz2d-1': ['specviz2d-0']}
        if self._app.config == 'mosviz':
            return {'mosviz-1': ['mosviz-2:matched'],
                    'mosviz-2': ['mosviz-1']}
        if self._app.config == 'deconfigged':
            # dynamic matched viewers
            matched_markers = {}
            for viewer_id, viewer in self._app._viewer_store.items():
                if isinstance(viewer, Spectrum1DViewer):
                    matched_markers[viewer_id] = [vid
                                                  for vid, v in self._app._viewer_store.items()
                                                  if isinstance(v, Spectrum2DViewer)]
                elif isinstance(viewer, Spectrum2DViewer):
                    matched_markers[viewer_id] = [f"{vid}:matched"
                                                  for vid, v in self._app._viewer_store.items()
                                                  if isinstance(v, Spectrum1DViewer)]
            return matched_markers
        return {}

    def as_text(self):
        return (f"{self.row1a_title} {self.row1a_text} {self.row1b_title} {self.row1b_text}".strip(),  # noqa
                f"{self.row2_title} {self.row2_text}".strip(),
                f"{self.row3_title} {self.row3_text}".strip())

    def as_dict(self):
        return self._dict

    def reset_coords_display(self, clear_rows=[1, 2, 3]):
        if 1 in clear_rows:
            self.row1a_title = '\u00A0'  # to force empty line if no other content
            self.row1a_text = ""
            self.row1b_title = ""
            self.row1b_text = ""
            self.row1_unreliable = False

        if 2 in clear_rows:
            self.row2_title = '\u00A0'
            self.row2_text = ""
            self.row2_unreliable = False

        if 3 in clear_rows:
            self.row3_title = '\u00A0'
            self.row3_text = ""
            self.row3_unreliable = False

        if clear_rows == [1, 2, 3]:
            self.icon = ""
            self._dict = {}

    def _viewer_mouse_clear_event(self, viewer, data=None):
        self.reset_coords_display()
        marker_ids = [viewer._reference_id] + self._matched_markers.get(viewer._reference_id, [])
        for marker_id in marker_ids:
            marks = self.marks.get(marker_id)
            if marks is not None:
                marks.visible = False
        self._app.state.show_toolbar_buttons = True

    def _viewer_mouse_event(self, viewer, data):
        if data['event'] in ('mouseleave', 'mouseenter'):
            self._viewer_mouse_clear_event(viewer, data)
            return

        # Don't process mousemove while a toolbar override is active to avoid
        # toolbar dropdown from closing
        if any(getattr(getattr(v, 'toolbar', None), 'tool_override_mode', '') != ''
               for v in self._app._viewer_store.values()):
            return

        if len(self._app.data_collection) < 1:
            self._viewer_mouse_clear_event(viewer)
            return

        # otherwise a mousemove event, we need to get cursor coordinates and update the display

        # Extract data coordinates - these are pixels in the reference image
        x = data['domain']['x']
        y = data['domain']['y']

        if x is None or y is None:  # Out of bounds
            self._viewer_mouse_clear_event(viewer)
            return

        self._app.state.show_toolbar_buttons = False

        # update last known cursor position (so another event like a change in layers can update
        # the coordinates with the last known position)
        self._x, self._y = x, y
        self.update_display(viewer, x=x, y=y)

    def _layers_changed(self, viewer):
        if self._x is None or self._y is None:
            return

        # update display for a (possible) change to the active layer based on the last known
        # cursor position
        self.update_display(viewer, self._x, self._y, mouseevent=False)

    @observe('dataset_selected')
    def _selected_dataset_changed(self, *args):
        if self.dataset_selected == 'auto':
            self.dataset_icon = 'mdi-auto-fix'
        elif self.dataset_selected == 'none':
            self.dataset_icon = 'mdi-cursor-default'
        else:
            self.dataset_icon = self._app.state.layer_icons.get(self.dataset_selected, '')

    def vue_next_layer(self, *args, **kwargs):
        self.dataset.select_next()

    def update_display(self, viewer, x, y, mouseevent=True):
        self._dict = {}
        # Check downstream-registered handlers first so they can override built-in viewer types
        # (e.g. a downstream viewer that inherits CubevizImageView but needs custom coords logic)
        for vcls, handler in self._viewer_update_handlers.items():
            if isinstance(viewer, vcls):
                handler(self, viewer, x, y, mouseevent=mouseevent)
                return
        if isinstance(viewer, (Spectrum1DViewer, RampvizProfileView)):
            self._spectrum_viewer_update(viewer, x, y, mouseevent=mouseevent)
        elif isinstance(viewer,
                        (Spectrum2DViewer,
                         ImvizImageView, CubevizImageView,
                         MosvizImageView, MosvizProfile2DView,
                         RampvizImageView)
                        ):
            self._image_viewer_update(viewer, x, y, mouseevent=mouseevent)

    def _image_shape_inds(self, image):
        # return the indices in image.shape for the x and y dimension, respectively
        if image.ndim == 3:
            # cubeviz case
            if self._spectral_axis_index == 0:
                return (2, 1)
            else:
                return (0, 1)  # (ix_shape, iy_shape)
        elif image.ndim == 2:
            return (1, 0)  # (ix_shape, iy_shape)
        else:  # pragma: no cover
            return (None, None)

    def _get_cube_value(self, image, arr, x, y, viewer):
        if image.ndim == 3:
            # cubeviz case:
            if self._spectral_axis_index == 0:
                return arr[viewer.state.slices[0], int(round(y)), int(round(x))]
            else:
                return arr[int(round(x)), int(round(y)), viewer.state.slices[-1]]
        elif image.ndim == 2:
            if isinstance(viewer, RampvizImageView):
                x, y = y, x
            return arr[int(round(y)), int(round(x))]
        else:  # pragma: no cover
            raise ValueError(f'does not support ndim={image.ndim}')

    def _image_viewer_update(self, viewer, x, y, mouseevent=True):
        # Display the current cursor coordinates (both pixel and world) as
        # well as data values. For now we use the first dataset in the
        # viewer for the data values.

        # Extract first dataset from visible layers and use this for coordinates - the choice
        # of dataset shouldn't matter if the datasets are linked correctly
        active_layer = viewer.active_image_layer
        if active_layer is None:
            self._viewer_mouse_clear_event(viewer)
            return

        if self.dataset.selected == 'auto':
            image = active_layer.layer
        elif self.dataset.selected == 'none':
            active_layer = viewer.layers[0].state
            image = viewer.layers[0].layer
        else:
            for layer in viewer.layers:
                if layer.layer.label == self.dataset.selected and layer.visible:
                    if isinstance(layer, BqplotImageSubsetLayerArtist):
                        # cannot expose info for spatial subset layers
                        continue
                    active_layer = layer.state
                    image = layer.layer
                    break
            else:
                image = None

        # If there is one, get the associated DQ layer for the active layer:
        associated_dq_layers = None
        available_plugins = [tray_item['name'] for tray_item in self._app.state.tray_items]
        if 'g-data-quality' in available_plugins:
            assoc_children = self._app._get_assoc_data_children(active_layer.layer.label)
            if assoc_children:
                data_quality_plugin = self._app.get_tray_item_from_name('g-data-quality')
                viewer_obj = self._app.get_viewer(viewer)
                associated_dq_layers = data_quality_plugin.get_dq_layers(viewer_obj)

        unreliable_pixel, unreliable_world = False, False

        self._dict['axes_x'] = x
        self._dict['axes_x:unit'] = 'pix'
        self._dict['axes_y'] = y
        self._dict['axes_y:unit'] = 'pix'

        # set default empty values
        if self.dataset.selected != 'none' and image is not None:
            self.icon = self._app.state.layer_icons.get(image.label, '')  # noqa
            self._dict['data_label'] = image.label

        # Separate logic for each viewer type, ultimately needs to result in extracting sky coords.
        # NOTE: pixel_to_world axes order is opposite of array value axes order, so...
        #   3D: pixel_to_world(z, y, x) -> arr[x, y, z]
        #   2D: pixel_to_world(x, y) -> arr[y, x]
        if self.dataset.selected == 'none' or image is None:
            self.icon = 'mdi-cursor-default'
            self._dict['data_label'] = ''
            coords_status = False

        elif getattr(image, 'meta', {}).get('_importer', '') == 'SourceCatalogImporter':
            # only give mouseover for scatter layers if explicitly requested
            x, y, coords_status, (unreliable_world, unreliable_pixel) = viewer._get_real_xy(image, x, y)  # noqa

            xrange = abs(viewer.state.x_max - viewer.state.x_min)
            yrange = abs(viewer.state.y_max - viewer.state.y_min)

            scatter = layer.scatter_mark
            lyr_x, lyr_y = scatter.x, scatter.y
            if not len(lyr_x):
                self.reset_coords_display()
                return

            # NOTE: unlike specviz which determines the closest point in x per-layer,
            # this determines the closest point in x/y in pixel-space
            distsqs = ((lyr_x - x)/xrange)**2 + ((lyr_y - y)/yrange)**2
            cur_i = np.nanargmin(distsqs)
            cur_x, cur_y = float(lyr_x[cur_i]), float(lyr_y[cur_i])

            self._dict['axes_x'] = cur_x
            self._dict['axes_x:unit'] = 'pix'
            self._dict['axes_y'] = cur_y
            self._dict['axes_y:unit'] = 'pix'
            self._dict['data_label'] = image.label
            self._dict['pixel_x'] = float(x)
            self._dict['pixel_y'] = float(y)
            self._dict['pixel:unreliable'] = False

            self.row1_unreliable = False

            self.marks[viewer._reference_id].update_xy([cur_x], [cur_y])  # noqa
            self.marks[viewer._reference_id].visible = True

            coords_status = True
            sky = viewer.state.reference_data.coords.pixel_to_world(cur_x, cur_y).icrs

        elif isinstance(viewer, ImvizImageView):
            x, y, coords_status, (unreliable_world, unreliable_pixel) = viewer._get_real_xy(image, x, y)  # noqa

            if unreliable_world or unreliable_pixel:
                # if the mouseover coords are outside the bounding box of `image`,
                # extrapolate using the reference data layer as the image instead:
                image = viewer.state.reference_data

            if coords_status:
                try:
                    sky = image.coords.pixel_to_world(x, y).icrs
                except Exception:  # WCS might not be celestial
                    coords_status = False

        elif isinstance(viewer, CubevizImageView):
            # TODO: This assumes data_collection[0] is the main reference
            #  data for this application. This section will need to be updated
            #  when that is no longer true.
            # Hack to insert WCS for generated 2D and 3D images using FLUX cube WCS.
            if 'plugin' in getattr(image, 'meta', {}) and not image.coords:
                coo_data = self._app.data_collection[0]
            else:
                coo_data = image

            if data_has_valid_wcs(coo_data):
                data_wcs = coo_data.coords
                wcs_ndim = coo_data.ndim
            else:
                data_wcs = None

            if "spectral_axis_index" in getattr(coo_data, "meta", {}):
                self._spectral_axis_index = coo_data.meta["spectral_axis_index"]

            ref_data = viewer.state.reference_data
            if (ref_data is not None and ref_data is not image and
                    ref_data.meta.get(_wcs_only_label, False)):
                # aligned by WCS: the mouseover (x, y) are in the pixel frame of the
                # WCS-only reference layer, convert them to the frame of the cube
                ref_wcs = get_spatial_wcs(ref_data.coords)
                cube_wcs = get_spatial_wcs(data_wcs)
                if ref_wcs is None or cube_wcs is None:
                    self.reset_coords_display()
                    return
                x, y = list(map(float, pixel_to_pixel(ref_wcs, cube_wcs, x, y)))
                if not np.all(np.isfinite((x, y))):
                    self.reset_coords_display()
                    return

            if data_wcs:
                try:
                    if wcs_ndim == 3:
                        if self._spectral_axis_index == 0:
                            sky = data_wcs.pixel_to_world(x, y, viewer.slice)
                        else:
                            sky = data_wcs.pixel_to_world(viewer.slice, y, x)
                        sky = [coord for coord in sky if hasattr(coord, "icrs")][0].icrs
                    else:  # wcs_ndim == 2
                        sky = data_wcs.pixel_to_world(x, y).icrs
                except Exception:
                    coords_status = False
                else:
                    coords_status = True
            else:
                self.reset_coords_display()
                coords_status = False

            slice_plugin = self._app._jdaviz_helper.plugins.get('Slice', None)
            if slice_plugin is not None and len(image.shape) == 3:
                # float to be compatible with default value of nan
                self._dict['slice'] = float(viewer.slice)
                self._dict['spectral_axis'] = slice_plugin.value
                self._dict['spectral_axis:unit'] = slice_plugin._obj.value_unit

        elif isinstance(viewer, RampvizImageView):
            coords_status = False

            slice_plugin = self._app._jdaviz_helper.plugins.get('Slice', None)
            if slice_plugin is not None and len(image.shape) == 3:
                # float to be compatible with default value of nan
                self._dict['slice'] = float(viewer.slice)

        elif isinstance(viewer, MosvizImageView):

            if data_has_valid_wcs(image, ndim=2):
                try:
                    sky = image.coords.pixel_to_world(x, y).icrs
                except Exception:  # WCS might not be celestial  # pragma: no cover
                    coords_status = False
                else:
                    coords_status = True
            else:  # pragma: no cover
                self.reset_coords_display()
                coords_status = False

        elif isinstance(viewer, Spectrum2DViewer):
            self._dict['spectral_axis'] = self._dict['axes_x']
            self._dict['spectral_axis:unit'] = self._dict['axes_x:unit']
            self._dict['value'] = self._dict['axes_y']
            self._dict['value:unit'] = self._dict['axes_y:unit']
            coords_status = False

        if coords_status:
            celestial_coordinates = sky.to_string('hmsdms', precision=4, pad=True).split()
            celestial_coordinates_deg = sky.to_string('decimal', precision=10, pad=True).split()
            world_ra = celestial_coordinates[0]
            world_dec = celestial_coordinates[1]
            world_ra_deg = celestial_coordinates_deg[0]
            world_dec_deg = celestial_coordinates_deg[1]

            if "nan" in (world_ra, world_dec, world_ra_deg, world_dec_deg):
                self.reset_coords_display(clear_rows=[2, 3])
            else:
                self.row2_title = 'World'
                self.row2_text = f'{world_ra} {world_dec} (ICRS)'
                self.row2_unreliable = unreliable_world
                self.row3_title = ''
                self.row3_text = f'{world_ra_deg} {world_dec_deg} (deg)'

            self.row3_unreliable = unreliable_world
            self._dict['world_ra'] = sky.ra.value
            self._dict['world_dec'] = sky.dec.value
            self._dict['world:unreliable'] = unreliable_world
        elif isinstance(viewer, Spectrum2DViewer) and hasattr(getattr(image, 'coords', None),
                                                              'pixel_to_world'):
            # use WCS to expose the wavelength for a 2d spectrum shown in pixel space
            try:
                wave, _ = image.coords.pixel_to_world(x, y)
                if wave is not None:
                    wave = spectral_unit_conversion(wave.value,
                                                    wave.unit,
                                                    self._app._get_display_unit('spectral'),
                                                    with_unit=True)

                    self._dict['spectral_axis'] = wave.value
                    self._dict['spectral_axis:unit'] = wave.unit.to_string()
            except Exception:  # WCS might not be valid  # pragma: no cover
                coords_status = False
            else:
                coords_status = True
                self.row2_title = 'Wave'
                self.row2_text = f'{wave.value:10.5e} {wave.unit.to_string()}'
                self.row2_unreliable = False

                self.row3_title = '\u00A0'
                self.row3_text = ""
                self.row3_unreliable = False
        else:
            self.row2_title = '\u00A0'
            self.row2_text = ""
            self.row2_unreliable = False

            self.row3_title = '\u00A0'
            self.row3_text = ""
            self.row3_unreliable = False

        maxsize = int(np.ceil(np.log10(np.max(active_layer.layer.shape)))) + 3
        if unreliable_pixel or any(['nan' in map(str, (x, y))]):
            row1a_text = ""
            row1a_title = ""
        elif getattr(image, 'meta', {}).get('_importer', '') == 'SourceCatalogImporter':
            row1a_text = str(image.data['ID'][cur_i])
            row1a_title = 'Source ID'
        else:
            fmt = 'x={0:0' + str(maxsize) + '.1f} y={1:0' + str(maxsize) + '.1f}'
            row1a_text = fmt.format(x, y)
            row1a_title = 'Pixel'

        self.row1a_text = row1a_text
        self.row1a_title = row1a_title

        self.row1_unreliable = unreliable_pixel
        self._dict['pixel_x'] = float(x)
        self._dict['pixel_y'] = float(y)
        self._dict['pixel:unreliable'] = unreliable_pixel

        # Extract data values at this position.
        # TODO: for now we just use the first visible layer but we should think
        # of how to display values when multiple datasets are present.

        if self.dataset.selected == 'none' or image is None:
            # no data values to extract
            self.row1b_title = ''
            self.row1b_text = ''
            return

        # Extract data values at this position.
        # Check if shape is [x, y, z] or [y, x] and show value accordingly.
        ix_shape, iy_shape = self._image_shape_inds(image)

        if (
                (
                    ix_shape is not None and iy_shape is not None and
                    -0.5 < x < image.shape[ix_shape] - 0.5 and
                    -0.5 < y < image.shape[iy_shape] - 0.5
                    and hasattr(active_layer, 'attribute')
                ) and not (unreliable_world or unreliable_pixel)
        ):

            attribute = active_layer.attribute

            if isinstance(viewer, (ImvizImageView, MosvizImageView, Spectrum2DViewer)):
                value = image.get_data(attribute)[int(round(y)), int(round(x))]

                if associated_dq_layers is not None:
                    associated_dq_layer = associated_dq_layers[0]
                    dq_attribute = associated_dq_layer.state.attribute
                    dq_data = associated_dq_layer.layer.get_data(dq_attribute)
                    dq_value = dq_data[int(round(y)), int(round(x))]

                unit = u.Unit(image.get_component(attribute).units)
                try:
                    disp_unit = self._app._get_display_unit(attribute)
                except IndexError:
                    # no layers loaded, so no display unit set
                    disp_unit = None
                if (isinstance(viewer, (ImvizImageView, Spectrum2DViewer))
                        and unit != '' and disp_unit
                        and is_physical_flux_unit(unit)
                        and u.Unit(self._app._get_display_unit(attribute)).physical_type
                        not in ['frequency', 'wavelength', 'length']
                        and unit != self._app._get_display_unit(attribute)):
                    to_unit = self._app._get_display_unit(attribute)
                    if (is_unit_per_solid_angle(unit) and attribute == 'flux'):
                        to_unit = self._app._get_display_unit('sb')

                    try:
                        equivalencies = all_flux_unit_conversion_equivs(cube_wave=wave)
                    except UnboundLocalError:
                        # wave is not defined (image viewer without spectral axis)
                        equivalencies = None
                    converted = flux_unit_conversion(
                        value, unit, to_unit, equivalencies, with_unit=True)
                    # the applied unit may differ from to_unit (e.g. if the data is in
                    # a per-steradian unit but the app display is stuck in pix2)
                    value, unit = converted.value, converted.unit

            elif isinstance(viewer, (CubevizImageView, RampvizImageView)):
                arr = image.get_component(attribute).data
                unit = u.Unit(image.get_component(attribute).units)
                value = self._get_cube_value(
                    image, arr, x, y, viewer
                )

                # Avoid converting for moment maps / non-physical flux units
                if self.image_unit is not None and (is_physical_flux_unit(unit) and not unit_is_from_moment_map(unit)):  # noqa

                    # Create list of potentially needed equivalencies for flux/sb unit conversions
                    pixar_sr = self._app.data_collection[0].meta.get('PIXAR_SR', 1)
                    if viewer.slice_value is not None:
                        spectral_unit = self._app._get_display_unit('spectral')
                        cube_wave = viewer.slice_value * u.Unit(spectral_unit)
                    else:
                        cube_wave = None

                    equivalencies = all_flux_unit_conversion_equivs(pixar_sr,
                                                                    cube_wave)

                    converted = flux_unit_conversion(
                        value, unit, u.Unit(self.image_unit),
                        equivalencies, with_unit=True)
                    # the applied unit may differ from self.image_unit (e.g. if the data
                    # is in a per-steradian unit but the app display is stuck in pix2)
                    value, unit = converted.value, converted.unit

                if associated_dq_layers is not None:
                    associated_dq_layer = associated_dq_layers[0]
                    dq_attribute = associated_dq_layer.state.attribute
                    dq_data = associated_dq_layer.layer.get_data(dq_attribute)
                    dq_value = self._get_cube_value(image, dq_data, x, y, viewer)

            self.row1b_title = 'Value'

            if associated_dq_layers is not None:
                if np.isnan(dq_value):
                    dq_text = ''
                else:
                    dq_text = f' (DQ: {int(dq_value):d})'
            else:
                dq_text = ''
            self.row1b_text = f'{value:+10.5e} {unit}{dq_text}'
            if not isinstance(value, (float, np.floating)):
                self._dict['value'] = float(value)
            else:
                self._dict['value'] = value
            self._dict['value:unit'] = str(unit)
            self._dict['value:unreliable'] = unreliable_pixel
        else:
            self.row1b_title = ''
            self.row1b_text = ''

        if isinstance(viewer, Spectrum2DViewer):
            self.marks[viewer._reference_id].update_xy([x, x], [0, 1])
            self.marks[viewer._reference_id].visible = True

            for matched_marker_id in self._matched_markers.get(viewer._reference_id, []):
                if coords_status and hasattr(getattr(image, 'coords', None), 'pixel_to_world'):
                    # should already have wave computed from setting the coords-info
                    matched_viewer = self._app.get_viewer(matched_marker_id.split(':matched')[0])
                    matched_unit = matched_viewer.state.x_display_unit
                    if matched_unit is None:
                        # matched viewer has no data (e.g. all spectra removed), so there
                        # is no spectral axis to place the marker on
                        self.marks[matched_marker_id].visible = False
                        continue
                    wave_matched = spectral_unit_conversion(wave.value, wave.unit, matched_unit)
                    self.marks[matched_marker_id].update_xy([wave_matched, wave_matched], [0, 1])
                    self.marks[matched_marker_id].visible = True
                else:
                    # No WCS/wavelength mapping - use pixel coordinate directly
                    self.marks[matched_marker_id].update_xy([x, x], [0, 1])
                    self.marks[matched_marker_id].visible = True

    def _spectrum_viewer_update(self, viewer, x, y, mouseevent=True):
        def _cursor_fallback():
            self._dict['axes_x'] = x
            self._dict['axes_x:unit'] = str(viewer.state.x_display_unit)
            self._dict['axes_y'] = y
            self._dict['axes_y:unit'] = str(viewer.state.y_display_unit)
            self._dict['data_label'] = ''

        def _copy_axes_to_spectral():
            self._dict['spectral_axis'] = self._dict['axes_x']
            self._dict['spectral_axis:unit'] = self._dict['axes_x:unit']
            self._dict['value'] = self._dict['axes_y']
            self._dict['value:unit'] = self._dict['axes_y:unit']

        if not len(viewer.state.layers):
            return

        self.row1a_title = 'Cursor'
        self.row1a_text = f'{x:10.5e}, {y:10.5e}'

        # show the locked marker/coords only if either no tool or the default tool is active
        if self.dataset.selected == 'none':
            self.row2_title = '\u00A0'
            self.row2_text = ''
            self.row3_title = '\u00A0'
            self.row3_text = ''
            self.icon = 'mdi-cursor-default'
            self.marks[viewer._reference_id].visible = False
            _cursor_fallback()
            _copy_axes_to_spectral()
            return

        # Snap to the closest data point, not the actual mouse location.
        sp = None
        closest_i = None
        closest_wave = None
        closest_flux = None
        closest_icon = 'mdi-cursor-default'
        closest_distance = None
        closest_extracted_from = None
        for lyr in viewer.state.layers:
            if self.dataset.selected == 'auto' and not lyr.visible:
                continue
            if self.dataset.selected != 'auto' and self.dataset.selected != lyr.layer.label:
                continue

            if ((not isinstance(lyr.layer, BaseData)) or (lyr.layer.ndim not in (1, 3))):
                continue
            data_label = lyr.layer.label

            try:
                # Cache should have been populated when spectrum was first plotted.
                # But if not (maybe user changed statistic), we cache it here too.
                cache_key = lyr.layer.label
                if cache_key in self._app._get_object_cache:
                    sp = self._app._get_object_cache[cache_key]
                else:
                    sp = self._specviz_helper.get_data(data_label=data_label)
                    self._app._get_object_cache[cache_key] = sp

                # Calculations have to happen in the frame of viewer display units.
                # We can just use to_value here rather than spectral_unit_conversion
                # because we are converting to the viewer display unit, which should be
                # compatible with the data unit and doesn't need the safeguards there.
                # TODO: Revisit this and see what happens with viewers in units
                # of pixels, I don't - think that scenario is covered by tests
                disp_wave = sp.spectral_axis.to_value(viewer.state.x_display_unit, u.spectral())

                # temporarily here, may be removed after upstream units handling
                # or will be generalized for any sb <-> flux
                # Create list of potentially needed equivalencies for flux/sb unit conversions
                pixar_sr = self._app.data_collection[0].meta.get('PIXAR_SR', 1)
                equivalencies = all_flux_unit_conversion_equivs(pixar_sr,
                                                                sp.spectral_axis)

                if sp.flux.unit is not None and viewer.state.y_display_unit is not None:
                    disp_flux = flux_unit_conversion(
                        sp.flux.value, sp.flux.unit,
                        viewer.state.y_display_unit,
                        equivalencies, with_unit=False)  # noqa: E501
                else:
                    disp_flux = sp.flux

                # Out of range in spectral axis.
                if (self.dataset.selected != lyr.layer.label and
                        (x < disp_wave.min() or x > disp_wave.max())):
                    continue

                cur_i = np.argmin(abs(disp_wave - x))
                cur_wave = disp_wave[cur_i]
                cur_flux = disp_flux[cur_i]

                dx = cur_wave - x
                dy = cur_flux - y
                cur_distance = math.sqrt(dx * dx + dy * dy)
                if (closest_distance is None) or (cur_distance < closest_distance):
                    closest_distance = cur_distance
                    closest_i = cur_i
                    closest_wave = cur_wave
                    closest_flux = cur_flux
                    closest_icon = self._app.state.layer_icons.get(lyr.layer.label, '')
                    closest_extracted_from = lyr.layer.meta.get('extracted_from', None)
                    self._dict['data_label'] = lyr.layer.label
            except Exception:  # nosec
                # Something is loaded but not the right thing
                continue

        if closest_wave is None:
            self.row2_title = '\u00A0'
            self.row2_text = ''
            self.row3_title = '\u00A0'
            self.row3_text = ''
            self.icon = 'mdi-cursor-default'
            self.marks[viewer._reference_id].visible = False
            _cursor_fallback()
            _copy_axes_to_spectral()
            return

        self.row2_title = 'Wave'
        self.row2_text = f'{closest_wave:10.5e} {viewer.state.x_display_unit}'
        self._dict['axes_x'] = closest_wave
        self._dict['axes_x:unit'] = viewer.state.x_display_unit
        if viewer.state.x_display_unit != u.pix:
            self.row2_text += f' ({int(closest_i)} pix)'
            if self._app.config == 'cubeviz':
                # float to be compatible with nan
                self._dict['slice'] = float(closest_i)
                self._dict['spectral_axis'] = closest_wave
                self._dict['spectral_axis:unit'] = viewer.state.x_display_unit
            else:
                # float to be compatible with nan
                self._dict['index'] = float(closest_i)

        if viewer.state.y_display_unit is None:
            flux_unit = ""
        else:
            flux_unit = viewer.state.y_display_unit
        self.row3_title = 'Flux'
        self.row3_text = f'{closest_flux:10.5e} {flux_unit}'
        self._dict['axes_y'] = closest_flux
        self._dict['axes_y:unit'] = str(viewer.state.y_display_unit)

        if closest_icon is not None:
            self.icon = closest_icon
        else:
            self.icon = ""

        _copy_axes_to_spectral()

        if mouseevent:
            self.marks[viewer._reference_id].update_xy([closest_wave], [closest_flux])
            self.marks[viewer._reference_id].visible = True
            for matched_marker_id in self._matched_markers.get(viewer._reference_id, []):
                # NOTE: this currently assumes the the matched marker is a vertical line with a
                # normalized y-scale
                if (closest_extracted_from is None or closest_extracted_from not in
                        self.marks[matched_marker_id].viewer.data_menu.data_labels_visible):
                    continue
                self.marks[matched_marker_id].update_xy([closest_i, closest_i], [0, 1])
                self.marks[matched_marker_id].visible = True
