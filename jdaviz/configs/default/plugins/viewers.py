from echo import delay_callback, CallbackProperty

import warnings

import numpy as np
from numpy.linalg import norm

from glue.config import data_translator
from glue.core import BaseData
from glue.core.edit_subset_mode import NewMode, ReplaceMode
from glue.core.exceptions import IncompatibleAttribute
from glue.core.link_helpers import LinkSame
from glue.core.message import EditSubsetMessage
from glue.core.roi import CircularAnnulusROI, CircularROI, EllipticalROI, RectangularROI
from glue.core.subset import Subset, ElementSubsetState
from glue.core.subset_group import GroupedSubset
from glue.viewers.histogram.state import HistogramViewerState
from glue.viewers.scatter.state import ScatterViewerState
from glue.viewers.scatter.state import ScatterLayerState as BqplotScatterLayerState
from glue.utils import avoid_circular

from glue_astronomy.spectral_coordinates import SpectralCoordinates
from glue_jupyter.bqplot.profile import BqplotProfileView
from glue_jupyter.bqplot.histogram import BqplotHistogramView
from glue_jupyter.bqplot.image import BqplotImageView
from glue_jupyter.bqplot.scatter import BqplotScatterView
from glue_jupyter.table import TableViewer

from astropy.utils import deprecated
from astropy import units as u
from astropy.nddata import (
    NDDataArray, StdDevUncertainty, VarianceUncertainty, InverseVariance
)
from specutils import Spectrum

from traitlets import Bool, Unicode

# table_viewer: temporary until glue-jupyter PR is merged; see that file for revert instructions.
from jdaviz.components.table_viewer import JdavizTableGlue  # noqa: E402

from jdaviz.components.toolbar_nested import NestedJupyterToolbar
from jdaviz.configs.default.plugins.data_menu import DataMenu
from jdaviz.core.aida_api import AIDAMixin
from jdaviz.core.astrowidgets_api import AstrowidgetsImageViewerMixin
from jdaviz.core.custom_units_and_equivs import _eqv_sb_per_pixel_to_per_angle
from jdaviz.core.events import (SnackbarMessage,
                                NewViewerMessage,
                                ViewerRemovedMessage,
                                ViewerVisibleLayersChangedMessage,
                                RestoreToolbarMessage,
                                TableSelectRowClickMessage)
from jdaviz.core.freezable_state import FreezableProfileViewerState
from jdaviz.core.marks import (LineUncertainties, ScatterMask,
                               OffscreenLinesMarks, TableSelectionMark)
from jdaviz.core.registries import viewer_registry
from jdaviz.core.template_mixin import WithCache, TemplateMixin, show_widget
from jdaviz.core.tools import _get_skycoords_from_table, _get_pixel_coords_from_table
from jdaviz.core.user_api import ViewerUserApi
from jdaviz.core.unit_conversion_utils import (is_unit_per_solid_angle,
                                               flux_unit_conversion,
                                               all_flux_unit_conversion_equivs)
from jdaviz.utils import (ColorCycler, get_subset_type, _wcs_only_label,
                          layer_is_image_data, layer_is_not_dq, layer_is_3d,
                          get_wcs_only_layer_labels, get_spatial_wcs)

uncertainty_str_to_cls_mapping = {
    "std": StdDevUncertainty,
    "var": VarianceUncertainty,
    "ivar": InverseVariance
}


__all__ = ['JdavizViewerMixin', 'WCSOrientationViewerMixin', 'JdavizViewerWindow',
           'JdavizProfileView',
           'ScatterViewer', 'HistogramViewer', 'JdavizTableViewer',
           'JdavizSourceCatalogTableViewer', 'JdavizSpectralLineTableViewer']

viewer_registry.add("g-profile-viewer", label="Profile 1D", cls=BqplotProfileView)
viewer_registry.add("g-image-viewer", label="Image 2D", cls=BqplotImageView)
viewer_registry.add("g-table-viewer", label="Table", cls=TableViewer)


class JdavizViewerMixin(WithCache):
    toolbar = None
    tools_nested = []
    _prev_limits = None
    _native_mark_classnames = ('Lines', 'LinesGL', 'FRBImage', 'Contour')

    def _sync_figure_aspect(self, *args, **kwargs):
        # Inactive tabs and hidden notebook cells can report a zero-size image.
        # glue-jupyter skips rendering these buffers, but its aspect calculation
        # still divides by their width. Retain the last usable aspect until the
        # view listener reports positive dimensions again.
        if self.shape is not None and min(self.shape) <= 0:
            return
        return super()._sync_figure_aspect(*args, **kwargs)

    def _on_mouse_interaction(self, interaction, data, buffers):
        """Override to block all mousemove events when a toolbar override is active."""
        if (data.get('event') == 'mousemove'
                and getattr(getattr(self, 'toolbar', None), 'tool_override_mode', '') != ''):
            return
        super()._on_mouse_interaction(interaction, data, buffers)

    def __init__(self, *args, **kwargs):
        # NOTE: anything here most likely won't be called by viewers because of inheritance order
        super().__init__(*args, **kwargs)

        # Allow each viewer to cycle through colors for each new addition to the viewer:
        self.color_cycler = ColorCycler()

        # Separate color cycler for scatter layers (catalogs) that has brighter colors,
        # starting with neon green
        self.scatter_color_cycler = ColorCycler()
        self.scatter_color_cycler.default_color_palette = [
            '#00FF00',  # neon green
            '#FF00FF',  # magenta
            '#00FFFF',  # cyan
            '#FF0000',  # red
            '#FFFF00',  # yellow
            '#FF8800',  # orange
            '#8800FF',  # purple
            '#0088FF',  # blue
        ]

        self._data_menu = DataMenu(viewer=self, app=self.jdaviz_app)

    @staticmethod
    def _is_circular_edit(old_roi, new_roi, rtol_move=1e-3, rtol_resize=0.25):
        """
        Classify the change from *old_roi* to *new_roi* for circular ROIs.

        Checks for moves, i.e. the radius is unchanged within a specified tolerance, and
        resizes, i.e. the radius is changed within a specified tolerance relative to
        the old radius.

        Parameters
        ----------
        old_roi : CircularROI
            The existing circular ROI.
        new_roi : CircularROI
            The newly proposed circular ROI.
        rtol_move : float, optional
            Relative tolerance for move-related comparisons.
        rtol_resize : float, optional
            Relative tolerance for resize-related comparisons.

        Returns
        -------
        edit_type : 'move', 'resize', or None
        """
        if old_roi.radius <= 0:
            return None

        # Move: radius unchanged.
        if abs(old_roi.radius - new_roi.radius) < rtol_move * max(old_roi.radius, 1):
            return 'move'

        # Resize: radius changed but center stayed very close
        dist = norm([new_roi.xc - old_roi.xc, new_roi.yc - old_roi.yc])
        if dist < (rtol_resize * max(old_roi.radius, 1)):
            return 'resize'

        return None

    @staticmethod
    def _is_annulus_edit(old_roi, new_roi, rtol_move=1e-3, rtol_resize=0.25):
        """
        Classify the change from *old_roi* to *new_roi* for annular ROIs.

        Checks for moves, i.e. the radii are unchanged within a specified tolerance, and
        resizes, i.e. the radii change but the new center stays within an area defined
        by the old radius and a specified tolerance.

        Parameters
        ----------
        old_roi : CircularAnnulusROI
            The existing annular ROI.
        new_roi : CircularAnnulusROI
            The newly proposed annular ROI.
        rtol_move : float, optional
            Relative tolerance for move-related comparisons.
        rtol_resize : float, optional
            Relative tolerance for resize-related comparisons.

        Returns
        -------
        edit_type : 'move', 'resize', or None
        """
        if old_roi.outer_radius == 0 or old_roi.outer_radius <= old_roi.inner_radius:
            return None

        # Move: both radii unchanged.
        if (abs(old_roi.inner_radius - new_roi.inner_radius) < rtol_move * max(old_roi.inner_radius, 1)  # noqa
                and abs(old_roi.outer_radius - new_roi.outer_radius) < rtol_resize * max(old_roi.outer_radius, 1)):  # noqa
            return 'move'

        # Resize: radii changed but center stayed very close
        dist = norm([new_roi.xc - old_roi.xc, new_roi.yc - old_roi.yc])
        if dist < (rtol_resize * max(old_roi.outer_radius, 1)):
            return 'resize'

        return None

    @staticmethod
    def _is_elliptical_edit(old_roi, new_roi, rtol_move=1e-3, rtol_resize=0.25):
        """
        Classify the change from *old_roi* to *new_roi* for elliptical ROIs.

        Checks for moves, i.e. the radii are unchanged within a specified tolerance, and
        resizes, i.e. either radius changes but the new center stays within an area defined
        by the old radius and a specified tolerance.

        Parameters
        ----------
        old_roi : EllipticalROI
            The existing elliptical ROI.
        new_roi : EllipticalROI
            The newly proposed elliptical ROI.
        rtol_move : float, optional
            Relative tolerance for move-related comparisons.
        rtol_resize : float, optional
            Relative tolerance for resize-related comparisons.

        Returns
        -------
        edit_type : 'move', 'resize', or None
        """
        size = max(old_roi.radius_x, old_roi.radius_y)
        if size <= 0 or min(old_roi.radius_x, old_roi.radius_y) <= 0:
            return None

        # Move: both radii unchanged.
        if (abs(old_roi.radius_x - new_roi.radius_x) < rtol_move * max(old_roi.radius_x, 1)
                and abs(old_roi.radius_y - new_roi.radius_y) < rtol_move * max(old_roi.radius_y, 1)):  # noqa
            return 'move'

        # Resize: radii changed but center stayed very close
        dist = norm([new_roi.xc - old_roi.xc, new_roi.yc - old_roi.yc])
        if dist < rtol_resize * max(size, 1):
            return 'resize'

        return None

    @staticmethod
    def _is_rectangular_edit(old_roi, new_roi, rtol_move=1e-3, rtol_resize=0.25):
        """
        Classify the change from *old_roi* to *new_roi* for rectangular ROIs.

        Checks for moves, i.e. the width and height are unchanged within
        a specified tolerance, and resizes, i.e. when dimensions change
        but the new center stays within an area defined by the old dimensions
        and a specified tolerance.

        Parameters
        ----------
        old_roi : RectangularROI
            The existing rectangular ROI.
        new_roi : RectangularROI
            The newly proposed rectangular ROI.
        rtol_move : float, optional
            Relative tolerance for move-related comparisons.
        rtol_resize : float, optional
            Relative tolerance for resize-related comparisons.

        Returns
        -------
        edit_type : 'move', 'resize', or None
        """
        old_w = old_roi.xmax - old_roi.xmin
        old_h = old_roi.ymax - old_roi.ymin
        new_w = new_roi.xmax - new_roi.xmin
        new_h = new_roi.ymax - new_roi.ymin

        size = max(old_w, old_h) / 2
        if size <= 0 or old_w <= 0 or old_h <= 0:
            return None

        # Move: same width and height.
        if (abs(old_w - new_w) < rtol_move * max(old_w, 1) and
                abs(old_h - new_h) < rtol_move * max(old_h, 1)):
            return 'move'

        # Resize: dimensions changed but center stayed very close
        old_cx = (old_roi.xmin + old_roi.xmax) / 2
        old_cy = (old_roi.ymin + old_roi.ymax) / 2
        new_cx = (new_roi.xmin + new_roi.xmax) / 2
        new_cy = (new_roi.ymin + new_roi.ymax) / 2
        dist = norm([new_cx - old_cx, new_cy - old_cy])
        if dist < rtol_resize * max(size, 1):
            return 'resize'

        return None

    def _is_roi_edit(self, old_roi, new_roi):
        """
        Classify the change from *old_roi* to *new_roi*.

        Parameters
        ----------
        old_roi : ROI
            The existing subset's ROI.
        new_roi : ROI
            The newly drawn ROI.

        Returns
        -------
        edit_type : 'move', 'resize', or None
        """
        if not isinstance(new_roi, type(old_roi)) or not isinstance(old_roi, type(new_roi)):
            return None

        handlers = [(CircularAnnulusROI, self._is_annulus_edit),
                    (CircularROI, self._is_circular_edit),
                    (EllipticalROI, self._is_elliptical_edit),
                    (RectangularROI, self._is_rectangular_edit)]

        for roi_type, handler in handlers:
            if isinstance(old_roi, roi_type):
                return handler(old_roi, new_roi)

        return None

    @staticmethod
    def _is_range_edit(old_range, new_range, rtol=1e-6):
        """
        Classify the change from *old_range* to *new_range* for 1-D ranges.

        Checks for moves, i.e. the width is unchanged within a specified tolerance, and
        resizes, i.e. when the width changes but one endpoint is fixed.

        Parameters
        ----------
        old_range : RangeSubsetState
            The existing 1-D subset state.
        new_range : ROI
            The new ROI with ``min`` and ``max`` attributes.
        rtol : float, optional
            Relative tolerance for the width comparison.

        Returns
        -------
        edit_type : 'move', 'resize', or None
        """
        if not (hasattr(new_range, 'min') and hasattr(new_range, 'max')):
            return None

        old_w = old_range.hi - old_range.lo
        new_w = new_range.max - new_range.min
        if old_w <= 0 or new_w <= 0:
            return None

        # Move: same width.
        if abs(new_w - old_w) < (rtol * max(abs(old_w), 1)):
            return 'move'

        # Resize: width changed, one endpoint fixed.
        if old_range.lo == new_range.min or old_range.hi == new_range.max:
            return 'resize'

        return None

    def apply_roi(self, roi, use_current=False):
        """
        Apply an ROI to the viewer.

        Detects whether the user is resizing or moving an existing
        subset. When detected and mode is NewMode, temporarily
        switches to ReplaceMode so the subset is modified in-place
        rather than duplicated.
        """
        from glue.core.subset import RoiSubsetState, RangeSubsetState

        edit_subset_mode = self.session.edit_subset_mode
        needs_override = False
        edit_type = None

        if (not getattr(self.jdaviz_app, '_importing_regions', False)
                and len(edit_subset_mode.edit_subset) > 0
                and edit_subset_mode.mode is NewMode):

            existing_state = edit_subset_mode.edit_subset[0].subset_state

            if isinstance(existing_state, RoiSubsetState):
                old_roi = existing_state.roi
                edit_type = self._is_roi_edit(old_roi, roi)
            elif isinstance(existing_state, RangeSubsetState):
                edit_type = self._is_range_edit(existing_state, roi)

            needs_override = edit_type is not None

        if needs_override and edit_type == 'move':
            # Warn when the new subset has identical dimensions to the
            # existing one, it will be treated as a move in-place rather
            # than a new subset.
            warnings.warn(
                'The new subset has the same dimensions as the '
                'existing subset and will be treated as a move '
                'operation. To create a new subset with the same '
                'dimensions, use import_region instead.',
                stacklevel=2)

        original_mode = edit_subset_mode.mode
        if needs_override:
            edit_subset_mode._mode = ReplaceMode

        try:
            super().apply_roi(roi, use_current=use_current)
        finally:
            if needs_override:
                edit_subset_mode._mode = original_mode

    @property
    def user_api(self):
        # default exposed user APIs.  Can override this method in any particular viewer.
        if not (isinstance(self, TableViewer) and self.__class__.__name__ == 'MosvizTableViewer'):
            # TODO: eventually remove data_labels_loaded
            # and data_labels_visible once deprecation period passes
            expose = ['data_labels_loaded', 'data_labels_visible', 'data_menu']
        else:
            expose = []
        # TODO: remove if-statement once configs removed
        if self.jdaviz_app.config not in ('imviz', 'specviz',
                                          'specviz2d', 'cubeviz',
                                          'mosviz', 'rampviz'):
            expose += ['clone_viewer', 'toggle_focus_mode']
        if isinstance(self, BqplotImageView):
            if isinstance(self, AstrowidgetsImageViewerMixin):
                expose += ['save',
                           'center_on', 'offset_by', 'zoom_level', 'zoom',
                           'colormap_options', 'set_colormap',
                           'stretch_options', 'stretch',
                           'autocut_options', 'cuts',
                           'marker', 'add_markers', 'remove_markers', 'reset_markers',
                           'blink_once', 'reset_limits', 'get_viewport_region']
            else:
                # cubeviz image viewers don't inherit from AstrowidgetsImageViewerMixin yet,
                # but also shouldn't expose set_limits because of equal aspect ratio concerns
                expose += []

            if isinstance(self, AIDAMixin):
                expose += ['set_viewport', 'get_viewport']
        elif isinstance(self, TableViewer):
            expose += ['add_column', 'rename_column', 'remove_column', 'set_column_sync']
        else:
            expose += ['set_limits', 'reset_limits', 'set_tick_format']
        return ViewerUserApi(self, expose=expose)

    @property
    def data_menu(self):
        return self._data_menu.user_api

    def _deprecated_data_menu(self):
        # temporary method to allow for opening new data-menu from old button.  This should
        # be removed anytime after the old button is removed (likely in 4.3)
        self.data_menu.open_menu()

    @property
    @deprecated(since="4.1", alternative="viewer.data_menu.data_labels_loaded")
    def data_labels_loaded(self):
        """
        List of data labels loaded in this viewer.

        Returns
        -------
        data_labels : list
            list of strings
        """
        return self.data_menu.data_labels_loaded

    @property
    @deprecated(since="4.1", alternative="viewer.data_menu.data_labels_visible")
    def data_labels_visible(self):
        """
        List of data labels visible in this viewer.

        Returns
        -------
        data_labels : list
            list of strings
        """
        return self.data_menu.data_labels_visible

    def _get_clone_viewer_reference(self):
        return self.jdaviz_helper._get_clone_viewer_reference(self.reference)

    def _clone_viewer_outside_app(self):
        new_viewer = type(self)(session=self.session)
        # TODO: this is needed for jdaviz only, without it it should also
        # work for glue-jupyter
        new_viewer._reference_id = self.reference_id + "_TODO_IS_THIS_OK?"
        d = self.state.as_dict()
        new_viewer.state.update_from_dict(d)

        for layer in self.layers:
            layer_state = layer.state
            new_layer = type(layer)(view=new_viewer, viewer_state=new_viewer.state,
                                    layer_state=layer_state)
            new_layer.update()
        return new_viewer

    def clone_viewer(self):
        name = self.jdaviz_helper._get_clone_viewer_reference(self.reference)

        self.jdaviz_app._on_new_viewer(NewViewerMessage(self.__class__,
                                                        data=None,
                                                        sender=self.jdaviz_app),
                                       vid=name, name=name)

        new_viewer = self.jdaviz_app.get_viewer(name)

        visible_layers = self.data_menu.data_labels_visible
        for layer in self.data_menu.data_labels_loaded[::-1]:
            visible = layer in visible_layers
            new_viewer.data_menu.add_data(layer)
            if hasattr(new_viewer.data_menu, 'set_layer_visibility'):
                new_viewer.data_menu.set_layer_visibility(layer, visible)
            # TODO: don't revert color when adding same data to a new viewer

        # allow viewers to set attributes (not in state) on cloned viewers
        for attr in getattr(self, '_clone_attrs', []):
            if hasattr(self, attr):
                setattr(new_viewer, attr, getattr(self, attr))
        new_viewer.state.update_from_dict(self.state.as_dict())

        for this_layer_state, new_layer_state in zip(self.state.layers, new_viewer.state.layers):
            for k, v in this_layer_state.as_dict().items():
                if k in ('layer',):
                    continue
                setattr(new_layer_state, k, v)

        return new_viewer._viewer_window.user_api

    def toggle_focus_mode(self, focus=None):
        """
        Toggle focus mode for this viewer.

        Parameters
        ----------
        focus : bool or None, optional
            If True, set focus to this viewer.  If False, unset focus if it is currently
            on this viewer.
            If None (default), toggle focus on this viewer.
        """
        curr_focus = self.jdaviz_app.state.focus_viewer
        if focus is None:
            # set to this viewer if not already, otherwise None
            new_focus = self.reference if curr_focus != self.reference else ''
        else:
            new_focus = self.reference if focus else ''
        self.jdaviz_app.state.focus_viewer = new_focus

    def reset_limits(self):
        """
        Reset viewer axes limits.
        """
        self.state.reset_limits()

    def set_limits(self, x_min=None, x_max=None, y_min=None, y_max=None):
        """
        Set viewer axes limits.

        Parameters
        ----------
        x_min : float or None, optional
            lower-limit of x-axis (in current axes units)
        x_max: float or None, optional
            upper-limit of x-axis (in current axes units)
        y_min : float or None, optional
            lower-limit of y-axis (in current axes units)
        y_max: float or None, optional
            upper-limit of y-axis (in current axes units)
        """
        for val in (x_min, x_max, y_min, y_max):
            if val is not None and not isinstance(val, (float, int, np.float32)):
                raise TypeError('All arguments must be None, int, or float, '
                                f'but got: {type(val)}')

        with delay_callback(self.state, 'x_min', 'x_max', 'y_min', 'y_max'):
            if x_min is not None:
                self.state.x_min = x_min
            if x_max is not None:
                self.state.x_max = x_max
            # NOTE: for some reason, setting ymax first avoids an issue
            # where back-to-back calls of get_limits and set_limits
            # give different results for y limits.
            if y_max is not None:
                self.state.y_max = y_max
            if y_min is not None:
                self.state.y_min = y_min

    def get_limits(self):
        """Return current viewer axes limits.

        Returns
        -------
        x_min, x_max, y_min, y_max : float
            Lower/upper X/Y limits, respectively.

        """
        return self.state.x_min, self.state.x_max, self.state.y_min, self.state.y_max

    def set_tick_format(self, fmt, axis):
        """
        Manually set the tick format of one of the axes.

        Parameters
        ----------
        fmt : str
            Format of tick marks.
            For example, ``'0.1e'`` to set scientific notation or ``'0.2f'`` to turn it off.
        axis : {x, y}
            The viewer axis.
        """
        if axis not in ('x', 'y'):
            raise ValueError("axis must be 'x' or 'y'")
        # Examples of values for fmt are '0.1e' or '0.2f'
        axis = {'x': 0, 'y': 1}[axis]
        self.figure.axes[axis].tick_format = fmt

    @property
    def native_marks(self):
        """
        Return all marks that are Lines/LinesGL objects (and not subclasses)
        """
        return [m for m in self.figure.marks
                if m.__class__.__name__ in self._native_mark_classnames]

    @property
    def custom_marks(self):
        """
        Return all marks that are not Lines/LinesGL objects (but can be subclasses)
        """
        return [m for m in self.figure.marks
                if m.__class__.__name__ not in self._native_mark_classnames]

    def _subscribe_to_layers_update(self):
        # subscribe to new layers
        self._expected_subset_layers = []
        self._layers_with_defaults_applied = []
        self.state.add_callback('layers', self._on_layers_update)

    def _get_layer(self, label):
        for layer in self.state.layers:
            if layer.layer.label == label:
                return layer

    def _apply_layer_defaults(self, layer_state):
        # Hide subsets on orientation layers to avoid rendering artifacts.
        if (layer_state.layer.label != layer_state.layer.data.label
                and layer_state.layer.data.meta.get(_wcs_only_label, False)):
            layer_state.visible = False

        if hasattr(layer_state, 'as_steps'):
            if layer_state.layer.label != layer_state.layer.data.label:
                # then this is a subset, so default based on the parent data layer
                layer_state.as_steps = self._get_layer(layer_state.layer.data.label).as_steps
            else:
                # default to not plotting with as_steps (despite glue defaulting to True)
                layer_state.as_steps = False
            # whenever as_steps changes, we need to redraw the uncertainties (if enabled)
            layer_state.add_callback('as_steps', self._show_uncertainty_changed)

        # set default size for scatter layers (e.g., catalog markers)
        # based on 1% of the average viewer dimension
        if isinstance(layer_state, BqplotScatterLayerState):

            # set the marker default size to 1% of the size of the viewer (average
            # x and y dimensions to account for viewer not being square), and
            # fall back on a 10 pt marker size if we can't get the viewer
            # dimensions for some reason (e.g., no image layers)
            marker_size = 10  # default fallback default for marker size in points d
            for layer in self.state.layers:
                if (hasattr(layer, 'layer') and
                        hasattr(layer.layer, 'data') and
                        hasattr(layer.layer.data, 'shape') and
                        len(layer.layer.data.shape) >= 2):
                    shape = layer.layer.data.shape
                    avg_dimension = (shape[-2] + shape[-1]) / 2
                    marker_size = avg_dimension * 0.01
                    # set a lower limit on marker size, which is the glue default
                    # of three pixels.
                    marker_size = max(marker_size, 3)
                    break

            layer_state.size = marker_size

        # use echo-validator to ensure visible sets & updates properly in plot options & data menu
        if (hasattr(layer_state, 'visible') and get_subset_type(layer_state.layer) != 'spatial'):
            layer_state.layer.visible = CallbackProperty()
            layer_state.add_callback('layer',
                                     self._expected_subset_layer_default,
                                     validator=True)

    def _expected_subset_layer_default(self, layer_state):
        if self.__class__.__name__ == 'RampvizImageView':
            # Do not override default for subsets as for some reason
            # this isn't getting called when they're first added, but rather when
            # the next state change is made (for example: manually changing the visibility)
            return

        # default visibility based on the visibility of the "parent" data layer
        if self.__class__.__name__ == 'RampvizProfileView':
            # Rampviz doesn't show subset profiles by default:
            layer_state.visible = False
        elif (self.__class__.__name__ == 'CubevizImageView' and
              get_subset_type(layer_state.layer) != 'spatial'):
            # set visibility of spectral subsets to false in Cubeviz image-viewers
            layer_state.visible = False
        else:
            layer_state.visible = self._get_layer(layer_state.layer.data.label).visible

    def _update_layer_icons(self):
        # update visible_layers (TODO: move this somewhere that can update on color change, etc)
        def _get_layer_color(layer):
            if isinstance(layer, BqplotScatterLayerState):
                # then this could be a scatter layer in an image viewer,
                # so we'll ignore the color_mode
                return layer.color
            if getattr(self.state, 'color_mode', None) == 'Colormaps':
                for subset in self.jdaviz_app.data_collection.subset_groups:
                    if subset.label == layer.layer.label:
                        # then we still want to show the color for a subset
                        return layer.color
                # then this is a data-layer in colormap mode, so we'll ignore the color
                return ''
            return getattr(layer, 'color', '')

        def _get_layer_linewidth(layer):
            linewidth = getattr(layer, 'linewidth', 0)
            return min(linewidth, 6)

        def _get_layer_info(layer):
            if 'Trace' in layer.layer.data.meta:
                return "mdi-chart-line-stacked", None

            for subset in self.jdaviz_app.data_collection.subset_groups:
                if subset.label == layer.layer.label:
                    subset_type = get_subset_type(subset)
                    if subset_type == 'spatial':
                        return "mdi-chart-scatter-plot", subset_type
                    else:
                        return "mdi-chart-bell-curve", subset_type
            return "", None

        visible_layers = {}
        for layer in self.state.layers[::-1]:
            layer_is_wcs_only = (
                    hasattr(layer.layer, 'meta') and
                    layer.layer.meta.get(_wcs_only_label, False)
            )
            if layer.visible and not layer_is_wcs_only:
                prefix_icon, subset_type = _get_layer_info(layer)
                if (
                    subset_type == 'spatial' and
                    self.__class__.__name__ in ('CubevizProfileView',
                                                'RampvizProfileView',
                                                'Spectrum1DViewer')
                ):
                    # do not show spatial subsets in profile viewer
                    continue
                visible_layers[layer.layer.label] = {'color': _get_layer_color(layer),
                                                     'linewidth': _get_layer_linewidth(layer),
                                                     'prefix_icon': prefix_icon}

        self._data_menu.visible_layers = visible_layers

    @avoid_circular
    def _on_layers_update(self, layers=None):
        if self.__class__.__name__ == 'MosvizTableViewer':
            # MosvizTableViewer uses this as a mixin, but we do not need any of this layer
            # logic there
            return

        viewer_item = self.jdaviz_app._viewer_item_by_id(self.reference_id)
        if viewer_item is None:
            return
        selected_data_items = viewer_item.get('selected_data_items', {})

        # update selected_data_items
        for data_id, visibility in selected_data_items.items():
            label = next((x['name'] for x in self.jdaviz_app.state.data_items
                          if x['id'] == data_id), None)

            visibilities = []
            for layer in self.state.layers:
                if layer.layer.data.label == label:
                    visibilities.append(layer.visible)
            if np.all(visibilities):
                selected_data_items[data_id] = 'visible'
            elif np.any(visibilities):
                selected_data_items[data_id] = 'mixed'
            else:
                selected_data_items[data_id] = 'hidden'

        self._update_layer_icons()

        # we'll make a deepcopy so that we can remove entries from the self._expected_subset_layers
        # to avoid recursion, but also handle multiple layers for the same subset
        expected_subset_layers = self._expected_subset_layers[:]
        for layer in self.state.layers:
            layer_info = {'data_label': layer.layer.data.label,
                          'layer_label': layer.layer.label}
            if layer_info not in self._layers_with_defaults_applied:
                self._layers_with_defaults_applied.append(layer_info)
                self._apply_layer_defaults(layer)

            if layer.layer.label in expected_subset_layers:
                if layer.layer.label in self._expected_subset_layers:
                    self._expected_subset_layers.remove(layer.layer.label)
                self._expected_subset_layer_default(layer)

        self.hub.broadcast(ViewerVisibleLayersChangedMessage(
            viewer_reference=self.reference, visible_layers=selected_data_items, sender=self))

    def _on_subset_create(self, msg):
        from jdaviz.configs.mosviz.plugins.viewers import MosvizTableViewer
        if isinstance(self, MosvizTableViewer):
            # MosvizTableViewer uses this as a mixin, but we do not need any of this layer
            # logic there
            return

        # NOTE: the subscription to this method is handled in ConfigHelper
        # we don't have access to the actual subset yet to tell if its spectral or spatial, so
        # we'll store the name of this new subset and change the default linewidth when the
        # layers are added
        if not hasattr(self, '_expected_subset_layers'):
            return
        if msg.subset.label not in self._expected_subset_layers and msg.subset.label:
            self._expected_subset_layers.append(msg.subset.label)

    def _on_subset_delete(self, msg):
        """
        This is needed to remove the "ghost" subset left over when the subset tool is active,
        and the active subset is deleted. https://github.com/spacetelescope/jdaviz/issues/2499
        is open to revert/update this if it ends up being addressed upstream in
        https://github.com/glue-viz/glue-jupyter/issues/401.
        """
        from jdaviz.configs.mosviz.plugins.viewers import MosvizTableViewer
        if isinstance(self, MosvizTableViewer):
            # MosvizTableViewer uses this as a mixin, but we do not need any of this layer
            # logic there
            return

        subset_tools = ['bqplot:truecircle', 'bqplot:rectangle', 'bqplot:ellipse',
                        'bqplot:circannulus', 'bqplot:xrange']

        if not len(self.session.edit_subset_mode.edit_subset):
            if self.toolbar.active_tool_id in subset_tools:
                if (hasattr(self.toolbar, "default_tool_priority") and
                        len(self.toolbar.default_tool_priority)):
                    self.toolbar.active_tool_id = self.toolbar.default_tool_priority[0]
                else:
                    self.toolbar.active_tool_id = None

    @property
    def active_image_layer(self):
        """Active image layer in the viewer, if available."""
        # Find visible layers
        visible_layers = [layer for layer in self.state.layers
                          if (layer.visible and
                              layer_is_image_data(layer.layer) and
                              layer_is_not_dq(layer.layer) and
                              (getattr(layer, 'bitmap_visible', False) or
                               getattr(layer, 'contour_visible', False)))]
        if len(visible_layers) == 0:
            return None

        z_order = [layer.zorder for layer in visible_layers]
        active_index = np.argmax(z_order)
        return visible_layers[active_index]

    @property
    def active_cube_layer(self):
        """Active cube layer in the viewer, if available."""
        # Find visible layers
        visible_layers = [layer for layer in self.state.layers
                          if (layer.visible and
                              layer_is_3d(layer.layer) and
                              layer_is_not_dq(layer.layer) and
                              (layer.bitmap_visible or layer.contour_visible))]
        if len(visible_layers) == 0:
            return None

        return visible_layers[-1]

    def initialize_toolbar(self, default_tool_priority=[]):
        # NOTE: this overrides glue_jupyter.IPyWidgetView
        self.toolbar = NestedJupyterToolbar(self, self.tools_nested, default_tool_priority)

    @property
    def tools(self):
        # NOTE: this overrides the default list of tools for the BasicJupyterToolbar by
        # returning a flattened version of self.tools_nested
        return list(self.toolbar.tools.keys())

    @property
    def jdaviz_app(self):
        """The Jdaviz application tied to the viewer."""
        return self.session.jdaviz_app

    @property
    def jdaviz_helper(self):
        """The Jdaviz configuration helper tied to the viewer."""
        return self.jdaviz_app._jdaviz_helper

    @property
    def hub(self):
        return self.session.hub

    @property
    def reference_id(self):
        return self._reference_id

    @property
    def reference(self):
        return self.jdaviz_app._viewer_item_by_id(self.reference_id).get('reference')

    @property
    def _ref_or_id(self):
        reference = getattr(self, 'reference', None)
        if reference is not None:
            return reference
        return self.reference_id

    def set_plot_axes(self):
        # individual viewers can override to set custom axes labels/ticks/styling
        return


class WCSOrientationViewerMixin:
    """
    Methods shared by viewers that support WCS alignment through the Orientation plugin.
    """

    @property
    def first_loaded_data(self):
        """
        Data that is first loaded into the viewer, returns `None` if no real data is loaded.
        """
        for lyr in self.layers:
            data = lyr.layer
            if layer_is_image_data(data):
                return data

    def get_alignment_method(self, data_label):
        """Find the type of ``glue`` linking between the given
        data label with the reference data in viewer.

        Parameters
        ----------
        data_label : str
            Data label to look up.

        Returns
        -------
        align_by : {'pixels', 'wcs', 'self'}
            One of the link types accepted by the Orientation plugin
            or ``'self'`` if the data label belongs to the reference data itself.

        Raises
        ------
        ValueError
            Link look-up failed.

        """
        if len(self.session.application.data_collection) == 0:
            raise ValueError('No reference data for link look-up')

        ref_label = getattr(self.state.reference_data, 'label', None)
        if data_label == ref_label:
            return 'self'

        if ref_label in get_wcs_only_layer_labels(self.jdaviz_app):
            return 'wcs'

        align_by = None
        for elink in self.session.application.data_collection.external_links:
            elink_labels = (elink.data1.label, elink.data2.label)
            if data_label in elink_labels and ref_label in elink_labels:
                if isinstance(elink, LinkSame):  # Assumes WCS link never uses LinkSame
                    align_by = 'pixels'
                else:  # If not pixels, must be WCS
                    align_by = 'wcs'
                break  # Might have duplicate, just grab first match

        if align_by is None:
            raise ValueError(f'{data_label} not found in data collection external links')

        return align_by

    def _get_fov(self, wcs=None):

        if wcs is None:
            wcs = self.state.reference_data.coords
        wcs = get_spatial_wcs(wcs)
        if self.jdaviz_app._align_by != "wcs" or wcs is None:
            return

        # compute the mean of the height and width of the
        # viewer's FOV on ``data`` in world units:
        x_corners = [
            self.state.x_min,
            self.state.x_max,
            self.state.x_min
        ]
        y_corners = [
            self.state.y_min,
            self.state.y_min,
            self.state.y_max
        ]

        sky_corners = wcs.pixel_to_world(x_corners, y_corners)
        height_sky = abs(sky_corners[0].separation(sky_corners[2]))
        width_sky = abs(sky_corners[0].separation(sky_corners[1]))
        fov_sky = u.Quantity([height_sky, width_sky]).mean()
        return fov_sky

    def _get_center_skycoord(self, data=None):
        # get SkyCoord for the center of ``data`` in this viewer:
        x_cen = (self.state.x_min + self.state.x_max) * 0.5
        y_cen = (self.state.y_min + self.state.y_max) * 0.5

        if (self.jdaviz_app._align_by == "wcs" or data is None
                or data.label == self.state.reference_data.label):
            ref_wcs = get_spatial_wcs(self.state.reference_data.coords)
            if ref_wcs is None:
                return
            return ref_wcs.pixel_to_world(x_cen, y_cen)

        data_wcs = get_spatial_wcs(data.coords)
        if data_wcs is not None:
            return data_wcs.pixel_to_world(x_cen, y_cen)


class JdavizViewerWindow(TemplateMixin):
    """
    wraps a glue viewer in a single container that also includes
    the toolbar and data-menu, while redirecting user_api calls
    to the underlying viewer.
    """
    template_file = __file__, "../../../viewer_window.vue"

    id = Unicode().tag(sync=True)
    name = Unicode().tag(sync=True)
    reference = Unicode().tag(sync=True)
    config = Unicode().tag(sync=True)
    figure_widget = Unicode().tag(sync=True)
    toolbar_widget = Unicode().tag(sync=True)
    data_menu_widget = Unicode().tag(sync=True)
    tool_override_mode = Unicode("").tag(sync=True)

    viewer_destroyed = Bool(False).tag(sync=True)
    focus_mode = Bool(False).tag(sync=True)
    coords_info_widget = Unicode("").tag(sync=True)
    coords_info_has_data = Bool(False).tag(sync=True)
    coords_info_icon = Unicode("").tag(sync=True)
    coords_info_dataset_icon = Unicode("").tag(sync=True)

    def __init__(self, viewer, *args, reference="", name="", **kwargs):
        super().__init__(*args, **kwargs)
        self.glue_viewer = viewer
        self.config = self._app.config

        vid = viewer._reference_id
        self.id = vid
        self.name = name or vid
        self.reference = reference or name or vid
        self.figure_widget = "IPY_MODEL_" + viewer.figure_widget.model_id
        self.toolbar_widget = "IPY_MODEL_" + viewer.toolbar.model_id if viewer.toolbar else ''
        self.data_menu_widget = 'IPY_MODEL_' + viewer._data_menu.model_id if hasattr(viewer, '_data_menu') else ''  # noqa

        # Link tool_override_mode from toolbar (only for NestedJupyterToolbar)
        if viewer.toolbar and hasattr(viewer.toolbar, 'tool_override_mode'):
            self.tool_override_mode = viewer.toolbar.tool_override_mode
            viewer.toolbar.observe(self._on_toolbar_override_change, names=['tool_override_mode'])

        # Track focus mode by observing app.state.focus_viewer
        coords_info = self._app.session.application._tools.get('g-coords-info')
        if coords_info is not None:
            self.coords_info_widget = "IPY_MODEL_" + coords_info.model_id
            self.coords_info_has_data = bool(coords_info.icon)
            self.coords_info_icon = coords_info.icon
            self.coords_info_dataset_icon = coords_info.dataset_icon

        self._app.state.add_callback('focus_viewer', self._on_focus_viewer_changed)
        # Set this manually here now that there's more code in _on_focus_viewer_changed
        self.focus_mode = (self._app.state.focus_viewer == self.reference)

    def _on_toolbar_override_change(self, change):
        self.tool_override_mode = change['new']

    def _on_toolbar_dropdown_active_changed(self, change):
        pass  # no-op, can be defined by subclasses

    def _on_focus_viewer_changed(self, *args):

        coords_info = self._app.session.application._tools.get('g-coords-info')
        focus_mode = (self._app.state.focus_viewer == self.reference)

        if self.focus_mode == focus_mode:
            return

        self.focus_mode = focus_mode

        # Add coords_info observe handlers if this viewer is being focused, remove if not
        if self.focus_mode:
            if ('icon' not in coords_info._trait_notifiers or
                    'change' not in coords_info._trait_notifiers['icon'] or
                    len(coords_info._trait_notifiers['icon']['change']) == 0):
                coords_info.observe(self._on_coords_info_icon_changed, names=['icon'])
                coords_info.observe(self._on_coords_info_dataset_icon_changed,
                                    names=['dataset_icon'])
        # Remove observers when un-focusing this viewer. This can't be an else because all
        # viewers have this triggered when any viewer is focused.
        elif self._app.state.focus_viewer in ('', None):
            coords_info.unobserve(None, names='icon')
            coords_info.unobserve(None, names='dataset_icon')

    def _on_coords_info_icon_changed(self, change):
        if self.coords_info_has_data != bool(change['new']):
            self.coords_info_has_data = bool(change['new'])
        if self.coords_info_icon != change['new']:
            self.coords_info_icon = change['new']

    def _on_coords_info_dataset_icon_changed(self, change):
        if self.coords_info_dataset_icon != change['new']:
            self.coords_info_dataset_icon = change['new']

    def vue_cycle_coords_dataset(self, *args):
        coords_info = self._app.session.application._tools.get('g-coords-info')
        if coords_info is not None:
            coords_info.dataset.select_next()

    @property
    def user_api(self):
        # expose show methods at this level and redirect others to the underlying viewers
        from jdaviz.core.user_api import ViewerWindowUserApi
        return ViewerWindowUserApi(self, expose=['show'])

    def _on_viewer_removed(self, msg):
        # subscription to ViewerRemovedMessage inherited from TemplateMixin
        super()._on_viewer_removed(msg)
        if msg.viewer_id == self.id:
            self.viewer_destroyed = True

    def show(self, loc="inline", title=None, height=None):  # pragma: no cover
        """Display the viewer window UI.

        Parameters
        ----------
        loc : str
            The display location determines where to present the viewer UI.
            Supported locations:

            "inline": Display the viewer inline in a notebook.

            "sidecar": Display the viewer in a separate JupyterLab window from the
            notebook, the location of which is decided by the 'anchor.' right is the default

                Other anchors:

                * ``sidecar:right`` (The default, opens a tab to the right of display)
                * ``sidecar:tab-before`` (Full-width tab before the current notebook)
                * ``sidecar:tab-after`` (Full-width tab after the current notebook)
                * ``sidecar:split-right`` (Split-tab in the same window right of the notebook)
                * ``sidecar:split-left`` (Split-tab in the same window left of the notebook)
                * ``sidecar:split-top`` (Split-tab in the same window above the notebook)
                * ``sidecar:split-bottom`` (Split-tab in the same window below the notebook)

                See `jupyterlab-sidecar <https://github.com/jupyter-widgets/jupyterlab-sidecar>`_
                for the most up-to-date options.

            "popout": Display the viewer in a detached display. By default, a new
            window will open. Browser popup permissions required.

                Other anchors:

                * ``popout:window`` (The default, opens Jdaviz in a new, detached popout)
                * ``popout:tab`` (Opens Jdaviz in a new, detached tab in your browser)

        title : str, optional
            The title of the sidecar tab.  Defaults to the name of the viewer.

            NOTE: Only applicable to a "sidecar" display.

        height : int, optional
            The height of the viewer display, in pixels.  Only applicable if loc is "inline".

        Notes
        -----
        If "sidecar" is requested in the "classic" Jupyter notebook, the viewer will appear inline,
        as only JupyterLab has a mechanism to have multiple tabs.
        """
        title = title if title is not None else self.name

        show_widget(self, loc=loc, title=title, height=height)


@viewer_registry("jdaviz-profile-viewer", label="Profile 1D")
class JdavizProfileView(JdavizViewerMixin, BqplotProfileView):
    # categories: zoom resets, zoom, pan, subset, select tools, shortcuts
    tools_nested = [
                    ['jdaviz:homezoom', 'jdaviz:prevzoom'],
                    ['jdaviz:boxzoom', 'jdaviz:xrangezoom', 'jdaviz:yrangezoom'],
                    ['jdaviz:panzoom', 'jdaviz:panzoom_x', 'jdaviz:panzoom_y'],
                    ['bqplot:xrange'],
                    ['jdaviz:viewer_focus_toggle', 'jdaviz:viewer_clone',
                     'jdaviz:viewer_popout']
                ]

    default_class = NDDataArray
    _state_cls = FreezableProfileViewerState
    _default_profile_subset_type = None

    def __init__(self, *args, **kwargs):
        default_tool_priority = kwargs.pop('default_tool_priority', [])
        super().__init__(*args, **kwargs)

        self._subscribe_to_layers_update()
        self.initialize_toolbar(default_tool_priority=default_tool_priority)
        self._offscreen_lines_marks = OffscreenLinesMarks(self)
        self.figure.marks = self.figure.marks + self._offscreen_lines_marks.marks

        self.state.add_callback('show_uncertainty', self._show_uncertainty_changed)

        self.display_mask = False

        # Change collapse function to sum
        default_collapse_function = kwargs.pop('default_collapse_function', 'sum')

        self.state.function = default_collapse_function

    def _expected_subset_layer_default(self, layer_state):
        super()._expected_subset_layer_default(layer_state)

        layer_state.linewidth = 3

    def data(self, cls=None):
        # Grab the user's chosen statistic for collapsing data
        statistic = getattr(self.state, 'function', None)
        data = []

        for layer_state in self.state.layers:
            if hasattr(layer_state, 'layer'):
                lyr = layer_state.layer

                # For raw data, just include the data itself
                if isinstance(lyr, BaseData):
                    _class = cls or self.default_class

                    if _class is not None:
                        cache_key = (lyr.label, statistic)
                        if cache_key in self.jdaviz_app._get_object_cache:
                            layer_data = self.jdaviz_app._get_object_cache[cache_key]
                        else:
                            # If spectrum, collapse via the defined statistic
                            if _class == Spectrum:
                                layer_data = lyr.get_object(cls=_class, statistic=statistic)
                            else:
                                layer_data = lyr.get_object(cls=_class)
                            self.jdaviz_app._get_object_cache[cache_key] = layer_data

                        data.append(layer_data)

                # For subsets, make sure to apply the subset mask to the layer data first
                elif isinstance(lyr, Subset):
                    layer_data = lyr

                    if _class is not None:
                        handler, _ = data_translator.get_handler_for(_class)
                        try:
                            layer_data = handler.to_object(layer_data, statistic=statistic)
                        except IncompatibleAttribute:
                            continue
                    data.append(layer_data)

        return data

    def get_scales(self):
        fig = self.figure
        # Deselect any pan/zoom or subsetting tools so they don't interfere
        # with the scale retrieval
        if self.toolbar.active_tool is not None:
            self.toolbar.active_tool = None
        return {'x': fig.interaction.x_scale, 'y': fig.interaction.y_scale}

    def _show_uncertainty_changed(self, msg=None):
        # this is subscribed in init to watch for changes to the state
        # object since uncertainty handling is in jdaviz instead of glue/glue-jupyter
        if self.state.show_uncertainty:
            self._plot_uncertainties()
        else:
            self._clean_error()

    def show_mask(self):
        self.display_mask = True
        self._plot_mask()

    def clean(self):
        # Remove extra traces, in case they exist.
        self.display_mask = False
        self._clean_mask()

        # this will automatically call _clean_error via _show_uncertainty_changed
        self.state.show_uncertainty = False

    def _clean_mask(self):
        fig = self.figure
        fig.marks = [x for x in fig.marks if not isinstance(x, ScatterMask)]

    def _clean_error(self):
        fig = self.figure
        fig.marks = [x for x in fig.marks if not isinstance(x, LineUncertainties)]

    def add_data(self, data, color=None, alpha=None, **layer_state):
        """
        Overrides the base class to add markers for plotting
        uncertainties and data quality flags.

        Parameters
        ----------
        spectrum : :class:`glue.core.data.Data`
            Data object with the spectrum.
        color : obj
            Color value for plotting.
        alpha : float
            Alpha value for plotting.

        Returns
        -------
        result : bool
            `True` if successful, `False` otherwise.
        """
        # If this is the first loaded data, set things up for unit conversion.
        if len(self.layers) == 0:
            reset_plot_axes = True
        else:
            # Check if the new data flux unit is actually compatible since flux not linked.
            try:
                if (self.state.y_display_unit not in ['None', None, 'DN'] and
                   hasattr(data.get_component('flux').data, 'units')):
                    psc = data.meta.get('_pixel_scale_factor', None)
                    cube_wave = data.get_component('spectral')

                    eqv = all_flux_unit_conversion_equivs(pixar_sr=psc, cube_wave=cube_wave)
                    flux_unit_conversion(
                        [1, 1],
                        data.get_component('flux').data.units,
                        self.state.y_display_unit,
                        equivalencies=eqv)
            except Exception as e:
                # Raising exception here introduces a dirty state that messes up next load_data
                # but not raising exception also causes weird behavior unless we remove the data
                # completely.
                self.session.hub.broadcast(SnackbarMessage(
                    f"Failed to load {data.label}, so removed it: {repr(e)}",
                    sender=self, color='error', traceback=e))
                self.jdaviz_app.data_collection.remove(data)
                return False
            reset_plot_axes = False

        # The base class handles the plotting of the main
        # trace representing the profile itself.
        result = super().add_data(data, color, alpha, **layer_state)

        if reset_plot_axes:
            x_units = data.get_component(self.state.x_att.label).units

            y_axis_component = (
                'flux' if 'flux' in [comp.label for comp in self.state.layers[0].layer.components]
                else 'data'
            )
            y_units = data.get_component(y_axis_component).units
            with delay_callback(self.state, "x_display_unit", "y_display_unit"):
                self.state.x_display_unit = x_units if len(x_units) else None
                self.state.y_display_unit = y_units if len(y_units) else None
            self.set_plot_axes()

        self._plot_uncertainties()

        self._plot_mask()

        # Set default linewidth on any created spectral subset layers
        # NOTE: this logic will need updating if we add support for multiple cubes as this assumes
        # that new data entries (from model fitting or gaussian smooth, etc) will only be spectra
        # and all subsets affected will be spectral
        for layer in self.state.layers:
            if (isinstance(layer.layer, GroupedSubset)
                    and get_subset_type(layer.layer) == self._default_profile_subset_type
                    and layer.layer.data.label == data.label):
                layer.linewidth = 3

        return result

    def _plot_mask(self):
        if not self.display_mask:
            return

        # Remove existing mask marks
        self._clean_mask()

        # Loop through all active data in the viewer
        for index, layer_state in enumerate(self.state.layers):
            lyr = layer_state.layer
            comps = [str(component) for component in lyr.components]

            # Skip subsets
            if hasattr(lyr, "subset_state"):
                continue

            # Ignore data that does not have a mask component
            if "mask" in comps:
                mask = np.array(lyr['mask'].data)

                data_obj = lyr.data.get_object(cls=self.default_class)

                if self.default_class == Spectrum:
                    data_x = data_obj.spectral_axis.value
                    data_y = data_obj.flux.value
                else:
                    data_x = np.arange(data_obj.shape[-1])
                    data_y = data_obj.data.value

                # For plotting markers only for the masked data
                # points, erase un-masked data from trace.
                y = np.where(np.asarray(mask) == 0, np.nan, data_y)

                # A subclass of the bqplot Scatter object, ScatterMask places
                # 'X' marks where there is masked data in the viewer.
                color = layer_state.color
                alpha_shade = layer_state.alpha / 3
                mask_line_mark = ScatterMask(scales=self.scales,
                                             marker='cross',
                                             x=data_x,
                                             y=y,
                                             stroke_width=0.5,
                                             colors=[color],
                                             default_size=25,
                                             default_opacities=[alpha_shade]
                                             )
                # Add mask marks to viewer
                self.figure.marks = list(self.figure.marks) + [mask_line_mark]

    def _plot_uncertainties(self):
        if not self.state.show_uncertainty:
            return

        # Remove existing error bars
        self._clean_error()

        # Loop through all active data in the viewer
        for index, layer_state in enumerate(self.state.layers):
            lyr = layer_state.layer

            # Skip subsets
            if hasattr(lyr, "subset_state"):
                continue

            comps = [str(component) for component in lyr.components]

            # Ignore data that does not have an uncertainty component
            if "uncertainty" in comps:  # noqa
                error = np.array(lyr['uncertainty'].data)

                # ensure that the uncertainties are represented as stddev:
                uncertainty_type_str = lyr.meta.get('uncertainty_type', 'stddev')
                uncert_cls = uncertainty_str_to_cls_mapping[uncertainty_type_str]
                error = uncert_cls(error).represent_as(StdDevUncertainty).array

                if 'spectral_axis_index' in lyr.data.meta:
                    spectral_axis_index = lyr.data.meta['spectral_axis_index']
                else:
                    # We have to make an assumption in this case.
                    # TODO: Should we have other handling for non-spectral data (e.g. light curves?)
                    spectral_axis_index = -1

                data_obj = lyr.data.get_object(cls=self.default_class, statistic=None)

                lyr_coords = lyr.data.coords

                if isinstance(lyr_coords, SpectralCoordinates):
                    spectral_wcs = lyr_coords
                    data_x = spectral_wcs.pixel_to_world_values(
                        np.arange(lyr.data.shape[spectral_axis_index])
                    )
                    if isinstance(data_x, tuple):
                        data_x = data_x[0]
                else:
                    if hasattr(lyr_coords, 'spectral_wcs'):
                        spectral_wcs = lyr_coords.spectral_wcs
                    elif hasattr(lyr_coords, 'spectral'):
                        spectral_wcs = lyr_coords.spectral
                    elif hasattr(lyr_coords, "world_n_dim") and lyr_coords.world_n_dim == 1:
                        # 1D GWCS in this case, just use the coords
                        spectral_wcs = lyr_coords
                    data_x = spectral_wcs.pixel_to_world(
                        np.arange(lyr.data.shape[spectral_axis_index])
                    )

                data_y = data_obj.data

                # The shaded band around the spectrum trace is bounded by
                # two lines, above and below the spectrum trace itself.
                data_x_list = np.ndarray.tolist(data_x)
                x = [data_x_list, data_x_list]
                y = [np.ndarray.tolist(data_y - error),
                     np.ndarray.tolist(data_y + error)]

                if layer_state.as_steps:
                    for i in (0, 1):
                        a = np.insert(x[i], 0, 2*x[i][0] - x[i][1])
                        b = np.append(x[i], 2*x[i][-1] - x[i][-2])
                        edges = (a + b) / 2
                        x[i] = np.concatenate((edges[:1], np.repeat(edges[1:-1], 2), edges[-1:]))
                        y[i] = np.repeat(y[i], 2)
                x, y = np.asarray(x), np.asarray(y)

                # A subclass of the bqplot Lines object, LineUncertainties keeps
                # track of uncertainties plotted in the viewer. LineUncertainties
                # appear with two lines and shaded area in between.
                color = layer_state.color
                alpha_shade = layer_state.alpha / 3
                error_line_mark = LineUncertainties(viewer=self,
                                                    x=[x],
                                                    y=[y],
                                                    scales=self.scales,
                                                    stroke_width=1,
                                                    colors=[color, color],
                                                    fill_colors=[color, color],
                                                    opacities=[0.0, 0.0],
                                                    fill_opacities=[alpha_shade,
                                                                    alpha_shade],
                                                    fill='between',
                                                    close_path=False
                                                    )

                # Add error lines to viewer
                self.figure.marks = list(self.figure.marks) + [error_line_mark]

    def set_plot_axes(self):
        # Set x and y axes labels for the spectrum viewer
        y_display_unit = self.state.y_display_unit
        y_unit = (
            u.Unit(y_display_unit) if y_display_unit and y_display_unit != 'None'
            else u.dimensionless_unscaled
        )

        # Get local units.
        locally_defined_flux_units = [
            u.Jy, u.mJy, u.uJy, u.MJy,
            u.W / (u.m**2 * u.Hz),
            u.eV / (u.s * u.m**2 * u.Hz),
            u.erg / (u.s * u.cm**2),
            u.erg / (u.s * u.cm**2 * u.Angstrom),
            u.erg / (u.s * u.cm**2 * u.Hz),
            u.ph / (u.s * u.cm**2 * u.Angstrom),
            u.ph / (u.s * u.cm**2 * u.Hz),
            u.bol, u.AB, u.ST
        ]

        # get square angle from 'sb' display unit
        sb_unit = self.jdaviz_app._get_display_unit(axis='sb')
        if sb_unit is not None:
            solid_angle_unit = is_unit_per_solid_angle(sb_unit, return_unit=True)
        else:
            solid_angle_unit = None

        # if solid angle is present in denominator, check physical type of numerator
        # if numerator is a flux type the display unit is a 'surface brightness', otherwise
        # default to the catchall 'flux density' label
        flux_unit_type = None

        for un in locally_defined_flux_units:
            locally_defined_sb_unit = un / solid_angle_unit if solid_angle_unit is not None else None  # noqa

            # create an equivalency for each flux unit for flux <> flux/pix2.
            # for similar reasons to the 'untranslatable units' issue, custom
            # equivs. can't be combined, so a workaround is creating an eqiv
            # for each flux that may need an additional equiv.
            angle_to_pixel_equiv = _eqv_sb_per_pixel_to_per_angle(un)

            if (locally_defined_sb_unit is not None
                    and y_unit.is_equivalent(locally_defined_sb_unit, angle_to_pixel_equiv)):
                flux_unit_type = "Surface Brightness"
            elif y_unit.is_equivalent(un):
                flux_unit_type = 'Flux'
            elif y_unit.is_equivalent(u.electron / u.s) or y_unit.physical_type == 'dimensionless':  # noqa
                # electron / s or 'dimensionless_unscaled' should be labeled counts
                flux_unit_type = "Counts"
            elif y_unit.is_equivalent(u.W):
                flux_unit_type = "Luminosity"
            if flux_unit_type is not None:
                # if we determined a label, stop checking
                break
        else:
            # default to Flux Density for flux density or uncaught types
            flux_unit_type = "Flux density"

        # Set x axes labels for the spectrum viewer
        x_disp_unit = self.state.x_display_unit
        x_unit = u.Unit(x_disp_unit) if x_disp_unit else u.dimensionless_unscaled

        if x_unit.is_equivalent(u.m):
            spectral_axis_unit_type = "Wavelength"
        elif x_unit.is_equivalent(u.Hz):
            spectral_axis_unit_type = "Frequency"
        elif x_unit.is_equivalent(u.pixel):
            spectral_axis_unit_type = "Pixel"
        elif x_unit.is_equivalent(u.dimensionless_unscaled):
            # case for rampviz
            spectral_axis_unit_type = "Group"
        else:
            spectral_axis_unit_type = str(x_unit.physical_type).title()

        with self.figure.hold_sync():
            self.figure.axes[0].label = f"{spectral_axis_unit_type}" + (
                f" [{self.state.x_display_unit}]"
                if self.state.x_display_unit not in ["None", None] else ""
            )
            self.figure.axes[1].label = f"{flux_unit_type}" + (
                f"[{self.state.y_display_unit}]"
                if self.state.y_display_unit not in ["None", None] else ""
            )

            # Make it so axis labels are not covering tick numbers.
            self.figure.fig_margin["left"] = 95
            self.figure.fig_margin["bottom"] = 60
            self.figure.send_state('fig_margin')  # Force update
            self.figure.axes[0].label_offset = "40"
            self.figure.axes[1].label_offset = "-70"
            # NOTE: with tick_style changed below, the default responsive ticks in bqplot result
            # in overlapping tick labels.  For now we'll hardcode at 8, but this could be removed
            # (default to None) if/when bqplot auto ticks react to styling options.
            self.figure.axes[1].num_ticks = 8

            # Set Y-axis to scientific notation
            self.figure.axes[1].tick_format = '0.1e'

            for i in (0, 1):
                self.figure.axes[i].tick_style = {'font-size': 15, 'font-weight': 600}


@viewer_registry("scatter-viewer", label="scatter")
class ScatterViewer(JdavizViewerMixin, BqplotScatterView):

    def __init__(self, session, *args, **kwargs):
        super().__init__(session, *args, **kwargs)

        # make y axis scientific notation for readibility
        self.figure.axes[1].tick_format = '0.1e'
        # offset y axis label so it doesn't cover y tick labels
        self.figure.axes[1].label_offset = "-50"

        # make axis labels a little smaller so that they're the same size, but the
        # y axis label fits
        self.figure.axes[0].axis_label_style = {'font-size': '12px'}  # x
        self.figure.axes[1].axis_label_style = {'font-size': '12px'}  # y

    # categories: zoom resets, zoom, pan, subset, select tools, shortcuts
    tools_nested = [
                    ['jdaviz:homezoom', 'jdaviz:prevzoom'],
                    ['jdaviz:boxzoom', 'jdaviz:xrangezoom', 'jdaviz:yrangezoom'],
                    ['jdaviz:panzoom', 'jdaviz:panzoom_x', 'jdaviz:panzoom_y'],
                    ['bqplot:xrange', 'bqplot:yrange', 'bqplot:rectangle'],
                    [],
                    ['jdaviz:viewer_focus_toggle', 'jdaviz:viewer_clone',
                     'jdaviz:viewer_popout']
                ]
    _state_cls = ScatterViewerState

    _native_mark_classnames = ('Scatter', 'ScatterGL')


@viewer_registry("histogram-viewer", label="histogram")
class HistogramViewer(JdavizViewerMixin, BqplotHistogramView):
    # categories: zoom resets, zoom, pan, subset, select tools, shortcuts
    tools_nested = [
                    ['jdaviz:homezoom', 'jdaviz:prevzoom'],
                    ['jdaviz:boxzoom', 'jdaviz:xrangezoom', 'jdaviz:yrangezoom'],
                    ['jdaviz:panzoom', 'jdaviz:panzoom_x', 'jdaviz:panzoom_y'],
                    ['bqplot:xrange'],
                    [],
                    ['jdaviz:viewer_focus_toggle', 'jdaviz:viewer_clone',
                     'jdaviz:viewer_popout']
                ]
    _state_cls = HistogramViewerState

    _native_mark_classnames = ('Bars', 'BarsGL')


def _role_labels_from_meta(meta):
    """Return the list of non-removable column names encoded in a glue Data meta dict.

    Two kinds of columns are protected:
    - The actual column names recorded by the loader (values of the ``_jdaviz_loader_*``
      keys), e.g. ``'SkyCoord_RA'`` or ``'xcentroid'``.
    - Fixed derived-column names (``'X'``, ``'Y'``, ``'ID'``) that jdaviz creates
      whenever the corresponding loader key is present, regardless of what the
      original column was called.
    """
    pairs = {'_jdaviz_loader_ra_col': None,
             '_jdaviz_loader_dec_col': None,
             '_jdaviz_loader_x_col': 'X',
             '_jdaviz_loader_y_col': 'Y',
             '_jdaviz_loader_id_col': 'ID',
             '_jdaviz_loader_linename_col': None,
             '_jdaviz_loader_spectral_loc_col': None
             }
    labels = [
        name
        for meta_key, derived_name in pairs.items()
        for name in (meta.get(meta_key), derived_name if meta_key in meta else None)
        if name
    ]
    # columns added by plugins (e.g. spectral-lines component columns) are also protected
    labels += [name for name in meta.get('_jdaviz_plugin_component_column', []) if name]
    return labels


@viewer_registry("table-viewer", label="Table")
class JdavizTableViewer(JdavizViewerMixin, TableViewer):
    """
    Table viewer for generic tabular data with no jdaviz-recognized
    special columns (e.g source position, line name, wavelength), as well as the
    base class for all specialized table viewers.

    This holds all the behavior shared by every table viewer (column
    add/rename/remove, role-metadata tracking, the base toolbar). Two
    subclasses differentiate catalog table viewer types jdaviz knows how to
    interpret and add their own viewer-creator registration, data-menu filter,
    and tools:

    * `JdavizSourceCatalogTableViewer` -- catalogs with RA/Dec or X/Y position
      columns. Adds the "active row" tool and cross-viewer row highlighting
      against image viewers.
    * `JdavizSpectralLineTableViewer` -- spectral line lists with a
      line-name and/or spectral-location column.

    Subclasses of ``JdavizTableViewer`` can adjust ``_excluded_subset_types``
    to exclude subsets irrelevant to their catalog kind (e.g. spatial subsets
    in source catalog viewers).
    """
    # categories: zoom resets, zoom, pan, subset, select tools, shortcuts
    # NOTE: no active-row-select tool here -- highlighting a row only makes
    # sense for catalogs with a known position (see JdavizSourceCatalogTableViewer).
    tools_nested = [
                    ['jdaviz:table_highlight_selected'],
                    ['jdaviz:table_zoom_to_selected'],
                    ['jdaviz:table_subset'],
                    ['jdaviz:table_add_column'],
                    ['jdaviz:table_columns_visible'],
                    ['jdaviz:viewer_focus_toggle', 'jdaviz:viewer_clone',
                     'jdaviz:viewer_popout']
                   ]

    # Name of the data-menu dataset filter applied in __init__. Subclasses
    # override this (before __init__, in the class definition) to restrict
    # themselves to their own catalog "kind" These filter names must be
    # registered with the data-menu dataset filter registry.
    _data_menu_filter = 'is_generic_table'
    _table_subset_draft = None

    # Subset types (as returned by ``get_subset_type``) that are never added
    # as layers to this viewer. Subclasses narrow this to the types that are
    # not meaningful for their catalog kind.
    _excluded_subset_types = ('spatial', 'spectral')

    def __init__(self, session, *args, **kwargs):
        default_tool_priority = kwargs.pop('default_tool_priority', [])
        super().__init__(session, *args, **kwargs)

        # table_viewer: replace default TableGlue with local override until upstream PR is merged
        self.widget_table = JdavizTableGlue(
            data=None,
            apply_filter=self.apply_filter,
            state=self.state,
        )
        self.widget_table.jdaviz_viewer = self

        self.state.add_callback('column_sync_state', self._update_column_sync_state)

        # enable scrolling: # https://github.com/glue-viz/glue-jupyter/pull/287
        self.widget_table.scrollable = True

        # hide checkboxes by default (shown when TableSubset tool is activated)
        self.widget_table.selection_enabled = False

        self.data_menu._obj.dataset.add_filter(self._data_menu_filter)

        self.widget_table.observe(lambda _: self.toolbar._update_tool_visibilities(),
                                  names=['checked'])
        # check tool visibility when data changes (e.g. row-link columns added)
        self.widget_table.observe(lambda _: self.toolbar._update_tool_visibilities(),
                                  names=['data'])

        # Inline column-header editing: re-sync role labels when data changes
        self.widget_table.observe(self._on_table_data_changed, names=['data'])
        self.widget_table.add_column_renamed_callback(self._sync_role_meta_on_rename)

        # Subscribe to RestoreToolbarMessage to clean up viewer-specific UI state
        # when toolbar is restored (e.g., by clicking X on custom toolbar)
        self.hub.subscribe(self, RestoreToolbarMessage,
                           handler=self._on_restore_toolbar)

        # Subscribe to ViewerRemovedMessage to clean up toolbar overrides
        # if this table viewer is removed while tools are active
        self.hub.subscribe(self, ViewerRemovedMessage,
                           handler=self._on_viewer_removed)

        # Build the toolbar with the correct default-tool priority
        self.initialize_toolbar(default_tool_priority=default_tool_priority)
        self.toolbar.observe(self._on_table_subset_toolbar_changed, names=['tool_override_mode'])
        self.hub.subscribe(self, EditSubsetMessage, handler=self._on_table_subset_target_changed)

    def _prepare_table_subset(self):
        """Capture a create/edit target before rebuilding the selection toolbars."""
        data = self.widget_table.data
        if data is None:
            self._table_subset_warning('Load a table before creating a table subset.')
            return
        targets = self.session.edit_subset_mode.edit_subset
        target = targets[0] if len(targets) == 1 else None
        if targets and (target is None or not self._is_table_subset(target, data)):
            self._table_subset_warning(
                'Only an explicit row subset created on this table can be edited here. '
                'Select a table subset or Create New in Subset Tools.')
            return
        rows = (np.flatnonzero(target.subset_state.to_mask(data)) if target is not None
                else np.array([], dtype=int))
        return {'target': target, 'data': data, 'rows': rows,
                'state': target.subset_state if target is not None else None,
                'selection': tuple(targets),
                'title': f'Editing: {target.label}' if target is not None
                else 'Table Subset Selection'}

    @staticmethod
    def _is_table_subset(target, data):
        # ElementSubsetState.data is the UUID, not a Glue Data instance.
        return (isinstance(target.subset_state, ElementSubsetState)
                and target.subset_state.data == data.uuid)

    def _table_subset_warning(self, text):
        self.hub.broadcast(SnackbarMessage(text, color='warning', sender=self))

    def _on_table_subset_target_changed(self, msg):
        draft = self._table_subset_draft
        selection = tuple(self.session.edit_subset_mode.edit_subset)
        if draft is None or selection == draft['selection']:
            return
        draft['selection'] = selection
        original = (() if draft['target'] is None else (draft['target'],))
        if selection != original:
            operation = (f'editing "{draft["target"].label}"' if draft['target'] is not None
                         else 'creating a new subset')
            self._table_subset_warning(
                f'This table tool is still {operation}. The selection change was ignored '
                'by this tool. Close and reopen it to edit the newly selected subset.')

    def _on_table_subset_toolbar_changed(self, change):
        draft = self._table_subset_draft
        if draft is not None and change['new'] != draft['title']:
            self._table_subset_draft = None
            if change['new']:
                self._table_subset_tool_open = False

    def _cancel_table_subset(self, reason):
        self._table_subset_draft = None
        self.toolbar.restore_tools()
        self._table_subset_warning(reason + ' Close and reopen the table subset tool to continue.')

    def _apply_table_subset(self):
        """Commit the captured table operation without changing global edit state."""
        draft = self._table_subset_draft
        if draft is None:
            return
        target, data = draft['target'], draft['data']
        dc = self.session.data_collection
        if data is not self.widget_table.data or data not in dc:
            self._cancel_table_subset('The table changed; pending subset edits were discarded.')
            return
        if target is not None and (target not in dc.subset_groups
                                   or not self._is_table_subset(target, data)
                                   or target.subset_state is not draft['state']
                                   or not np.array_equal(
                                       np.flatnonzero(target.subset_state.to_mask(data)),
                                       draft['rows'])):
            self._cancel_table_subset('The subset changed; pending table edits were discarded.')
            return
        rows = list(self.widget_table.checked)
        if target is None and not rows:
            return
        mode = self.session.edit_subset_mode.mode
        state = ElementSubsetState(indices=rows, data=data)
        # Clear before broadcasting the commit, so our own updates are not
        # mistaken for an external definition or edit-target change.
        self._table_subset_draft = None
        if target is None:
            target = dc.new_subset_group(subset_state=state)
            verb = 'created'
        else:
            target.subset_state = state
            verb = 'updated'
        if mode not in (NewMode, ReplaceMode):
            self.hub.broadcast(SnackbarMessage(
                f'Combination modes do not apply to table subsets. "{target.label}" '
                f'was {verb} to match the checked rows.', color='warning', sender=self))

    def _update_column_sync_state(self, *args):
        self.widget_table._update_columns()

    def add_subset(self, subset, *args, **kwargs):
        # Inspect the defining state, not the table data the subset propagated to.
        if get_subset_type(subset.subset_state) in self._excluded_subset_types:
            return False
        return super().add_subset(subset, *args, **kwargs)

    def _on_restore_toolbar(self, msg={}):
        """Hook for subclasses to clean up viewer-specific UI state (e.g.
        selection highlight marks) when the toolbar is restored."""
        self._table_subset_draft = None
        if getattr(self, '_table_subset_tool_open', False):
            # Restoration may activate TableRowSelect, but closing a subset
            # operation must still hide its membership checkboxes.
            self.widget_table.selection_enabled = False
            self._table_subset_tool_open = False

    def _on_viewer_removed(self, msg):
        """Hook for subclasses to clean up viewer-specific UI state if this
        table viewer is removed."""
        if msg.viewer_id == self.reference_id:
            self._table_subset_draft = None

    def _add_or_update_column(self, column_name, data=None):
        """
        Add a new column to the table or update it if it already exists.
        If data is None, the column will be filled with None-type values.
        """

        tab = self.widget_table
        nrows = tab.data.size

        # some input checking with informative error messages
        if column_name is None:
            raise ValueError("Column name must be provided.")

        try:
            column_name = str(column_name)
        except TypeError:
            raise ValueError("Column name must be convertible to a string.")

        if data is not None and len(data) != nrows:
            s = "Length of new column data does not match number of rows in the table."
            raise ValueError(s)

        if data is None:
            data = [None] * nrows

        if column_name in [c.label for c in tab.data.components]:
            # Update existing column with new data or NaN if data is None
            tab.data.update_components({tab.data.get_component(column_name): data})
        else:
            # Add new column
            tab.data.add_component(data, column_name)

    def add_column(self, column_name, data=None, fill_value=None):
        """
        Add a new data column to the table.

        Parameters
        ----------
        column_name : str
            The name of the column to add.
        data : list-like, optional
            The data for the column. Must be the same length as the number of
            rows in the table. If None, the column will be filled with
            ``fill_value``.
        fill_value : scalar, optional
            Value to use when ``data`` is None.  Defaults to ``None`` (stored
            as object-dtype None values). Pass ``np.nan`` for NaN-filled float
            columns or any string/number to pre-fill with a constant.

        Raises
        ------
        ValueError
            If column_name is not provided, not a string, or if data length does
            not match number of rows in the table.
        """
        # make sure column name is not in table already
        if column_name in [c.label for c in self.widget_table.data.components]:
            raise ValueError(f"Column '{column_name}' already exists in the table. Use update_column to update it instead.")  # noqa: E501

        if data is None and fill_value is not None:
            nrows = self.widget_table.data.shape[0]
            data = np.full(nrows, fill_value)

        self._add_or_update_column(column_name, data)

        # and make the new column editable

        # we already know column_name can safely be cast to a string from check
        # in _add_or_update_column
        column_name = str(column_name)
        cid = self.layers[0].layer.data.id[column_name]
        self.state.editable_components = list(self.state.editable_components) + [cid]
        self.state.renameable_components = list(self.state.renameable_components) + [cid]
        self.state.removable_components = list(self.state.removable_components) + [cid]

    def update_column(self, column_name, data):
        """
        Update the data in an existing column of the table.

        Parameters
        ----------
        column_name : str
            The name of the column to update.
        data : list-like
            The data for the column. Must be the same length as the number of
            rows in the table.

        Raises
        ------
        ValueError
            If column_name is not provided, not a string, or if data length does
            not match number of rows in the table.
        """
        # convert column_name to string, if possible, otherwise raise error
        try:
            column_name = str(column_name)
        except TypeError:
            raise ValueError("Column name must be convertible to a string.")

        # make sure column name is already in table before trying to update
        if column_name not in [c.label for c in self.widget_table.data.components]:
            raise ValueError(f"Column '{column_name}' does not exist in the table. Use add_column to add it first.")  # noqa: E501

        self._add_or_update_column(column_name, data)

    def set_column_sync(self, column_name, synced):
        """Enable or disable row-link syncing for a data-association column.

        Parameters
        ----------
        column_name : str
            Name of the ``Data: <viewer>`` column to toggle.
        synced : bool
            ``True`` to sync (default); ``False`` to disable.
        """
        self.state.column_sync_state = {**self.state.column_sync_state,
                                        column_name: bool(synced)}

    def get_column_sync(self, column_name):
        """Return the current sync state for a data-association column.

        Parameters
        ----------
        column_name : str
            Name of the column to query.

        Returns
        -------
        bool
            ``True`` if synced (default when not explicitly set).
        """
        return self.state.is_synced(column_name)

    def _sync_role_meta_on_rename(self, old_name, new_name):
        """Update role-metadata entries across all layers when a column is renamed."""
        for glue_data in self._iter_table_data():
            meta = getattr(glue_data, 'meta', None)
            if meta:
                for key in ('_jdaviz_loader_ra_col', '_jdaviz_loader_dec_col',
                            '_jdaviz_loader_x_col', '_jdaviz_loader_y_col',
                            '_jdaviz_loader_id_col', '_jdaviz_loader_linename_col',
                            '_jdaviz_loader_spectral_loc_col'):
                    if meta.get(key) == old_name:
                        meta[key] = new_name
                plugin_cols = meta.get('_jdaviz_plugin_component_column', [])
                if old_name in plugin_cols:
                    meta['_jdaviz_plugin_component_column'] = [
                        new_name if name == old_name else name for name in plugin_cols
                    ]
        self._update_component_permissions()

    def _on_table_data_changed(self, change):
        """
        Sync renameable/removable_components whenever table data is set.

        Reads from change['new'] rather than via _iter_table_data() because this
        observer fires before the layer is appended to self.layers.
        """
        data = change['new']
        if (self._table_subset_draft is not None
                and data is not self._table_subset_draft['data']):
            self._cancel_table_subset('The table changed; pending subset edits were discarded.')
        if data is None:
            self.state.renameable_components = []
            self.state.removable_components = []
            return
        meta = getattr(data, 'meta', {}) or {}
        role_labels = set(_role_labels_from_meta(meta))
        plugin_labels = set(meta.get('_jdaviz_plugin_component_column', []))
        self.state.renameable_components = [
            cid for cid in data.main_components if cid.label not in plugin_labels
        ]
        self.state.removable_components = [
            cid for cid in data.main_components if cid.label not in role_labels
        ]

    def _iter_table_data(self):
        """Yield each unique glue Data object visible in this viewer."""
        seen = set()
        for layer_artist in self.layers:
            data = layer_artist.layer
            if hasattr(data, 'data'):  # Subset
                data = data.data
            if id(data) not in seen:
                seen.add(id(data))
                yield data

    def _update_component_permissions(self):
        """Sync renameable/removable_components to state based on role assignments."""
        renameable = []
        removable = []
        for data in self._iter_table_data():
            meta = getattr(data, 'meta', {}) or {}
            role_labels = set(_role_labels_from_meta(meta))
            plugin_labels = set(meta.get('_jdaviz_plugin_component_column', []))
            for cid in data.main_components:
                if cid.label not in plugin_labels:
                    renameable.append(cid)
                if cid.label not in role_labels:
                    removable.append(cid)
        self.state.renameable_components = renameable
        self.state.removable_components = removable

    def rename_column(self, old_name, new_name):
        """
        Rename an existing column across all table data entries.

        Parameters
        ----------
        old_name : str
            Current name of the column.
        new_name : str
            New name for the column.

        Raises
        ------
        ValueError
            If ``old_name`` is not found in the table, or if it is a
            plugin-managed component column (e.g. added by Spectral Lines).
        """
        new_name = str(new_name).strip()
        if not new_name:
            raise ValueError("new_name must be a non-empty string.")
        found = False
        for glue_data in self._iter_table_data():
            if old_name in [c.label for c in glue_data.main_components]:
                meta = getattr(glue_data, 'meta', {}) or {}
                if old_name in meta.get('_jdaviz_plugin_component_column', []):
                    raise ValueError(
                        f"Column '{old_name}' is a protected column and cannot be renamed."
                    )
                glue_data.id[old_name].label = new_name
                found = True
        if not found:
            raise ValueError(f"Column '{old_name}' not found in the table.")
        self._sync_role_meta_on_rename(old_name, new_name)
        self.redraw()

    def remove_column(self, column_name):
        """
        Remove an existing column from all table data entries.

        Parameters
        ----------
        column_name : str
            Name of the column to remove.

        Raises
        ------
        ValueError
            If ``column_name`` is not found in the table, or if it is a
            protected role column (e.g. RA, Dec, X, Y, ID).
        """
        found = False
        for glue_data in self._iter_table_data():
            if column_name in [c.label for c in glue_data.main_components]:
                cid = glue_data.id[column_name]
                if cid not in self.state.removable_components:
                    raise ValueError(
                        f"Column '{column_name}' is a protected column and cannot be removed."
                    )
                self.state.editable_components = [
                    c for c in self.state.editable_components if c is not cid
                ]
                self.state.renameable_components = [
                    c for c in self.state.renameable_components if c is not cid
                ]
                self.state.removable_components = [
                    c for c in self.state.removable_components if c is not cid
                ]
                glue_data.remove_component(cid)
                found = True
        if not found:
            raise ValueError(f"Column '{column_name}' not found in the table.")


@viewer_registry("source-catalog-table-viewer", label="Catalog")
class JdavizSourceCatalogTableViewer(JdavizTableViewer):
    """
    Table viewer for source/object catalogs with RA/Dec and/or X/Y position
    columns.

    In addition to everything `JdavizTableViewer` provides, this adds the
    "active row" tool and cross-viewer row highlighting: checking a row here
    highlights the corresponding source in any open image viewers, and
    clicking a source in an image viewer selects (toggles) the nearest row
    here.
    """
    # categories: zoom resets, zoom, pan, subset, select tools, shortcuts
    tools_nested = [
                    ['jdaviz:table_row_select'],
                    ['jdaviz:table_highlight_selected'],
                    ['jdaviz:table_zoom_to_selected'],
                    ['jdaviz:table_subset'],
                    ['jdaviz:table_add_column'],
                    ['jdaviz:table_columns_visible'],
                    ['jdaviz:viewer_focus_toggle', 'jdaviz:viewer_clone',
                     'jdaviz:viewer_popout']
                   ]

    _data_menu_filter = 'is_source_catalog_table'
    # spatial subsets are meaningful for catalogs of sky/pixel positions
    _excluded_subset_types = ('spectral',)

    def __init__(self, session, *args, **kwargs):
        kwargs.setdefault('default_tool_priority', ['jdaviz:table_row_select'])
        super().__init__(session, *args, **kwargs)

        # Update selection highlight marks when checked rows (or whether
        # selection is enabled at all) change.
        self.widget_table.observe(self._on_checked_changed, names=['checked'])
        self.widget_table.observe(self._on_selection_enabled_changed, names=['selection_enabled'])

        # Subscribe to TableSelectRowClickMessage to handle clicks from image viewers
        self.hub.subscribe(self, TableSelectRowClickMessage,
                           handler=self._on_table_select_row_click)

    def _on_table_select_row_click(self, msg):
        """Handle click from image viewer to select/toggle closest table row."""
        # Only respond if this message is for this table viewer
        if msg.table_viewer_id != self.reference_id:
            return

        if not len(self.layers):
            return

        # Get pixel coordinates from the message (these are in reference data frame)
        click_x, click_y = msg.x, msg.y

        try:
            layer = self.layers[0].layer

            # Get sky coordinates for WCS-accurate comparison.
            # Click coordinates are in the viewer's reference frame, so catalog
            # coordinates must also be converted to that frame for proper matching.
            xs, ys = None, None
            skycoords = _get_skycoords_from_table(layer)

            if skycoords is not None:
                # Convert sky coordinates to pixels in the viewer's reference frame
                for viewer in self.jdaviz_app.get_viewers_of_cls('ImvizImageView'):
                    if viewer.state.reference_data is None:
                        continue
                    if viewer.state.reference_data.coords is None:
                        continue
                    pixel_result = viewer.state.reference_data.coords.world_to_pixel(skycoords)
                    xs, ys = pixel_result[0], pixel_result[1]
                    break
            else:
                # Fall back to pixel coordinates only if no sky coordinates available
                pixel_coords = _get_pixel_coords_from_table(layer)
                if pixel_coords is not None:
                    xs, ys = pixel_coords

            if xs is None or ys is None:
                return

            # Find nearest point and toggle its selection
            distsq = (xs - click_x)**2 + (ys - click_y)**2
            ind = int(np.argmin(distsq))

            current_checked = list(self.widget_table.checked)
            if ind in current_checked:
                current_checked.remove(ind)
            else:
                current_checked.append(ind)
            self.widget_table.checked = current_checked
        except Exception:  # nosec # pragma: no cover
            pass

    def _on_checked_changed(self, change):
        """Update highlight marks in image viewers when checked rows change."""
        self._update_selection_marks()

    def _on_selection_enabled_changed(self, change):
        """Show/hide selection marks when selection is enabled/disabled."""
        if not change['new']:
            # Selection disabled, clear all marks
            self._clear_selection_marks()
        else:
            # Selection enabled, update marks
            self._update_selection_marks()

    def _get_selection_mark(self, viewer):
        """Get or create a selection highlight mark for the given viewer."""
        matches = [mark for mark in viewer.figure.marks if isinstance(mark, TableSelectionMark)]
        if len(matches):
            return matches[0]
        mark = TableSelectionMark(viewer)
        viewer.figure.marks = viewer.figure.marks + [mark]
        return mark

    def _update_selection_marks(self):
        """Update selection highlight marks in all image viewers."""
        if not self.widget_table.selection_enabled:
            return

        checked_rows = self.widget_table.checked
        if not len(checked_rows) or not len(self.layers):
            self._clear_selection_marks()
            return

        layer = self.layers[0].layer

        # Get sky coordinates for WCS-accurate placement across different images.
        # Pixel coordinates from the catalog are in the catalog's original image frame,
        # which may differ from the viewer's reference data frame.
        skycoords = _get_skycoords_from_table(layer, checked_rows)
        pixel_coords = None
        if skycoords is None:
            # Fall back to pixel coordinates only if no sky coordinates available
            pixel_coords = _get_pixel_coords_from_table(layer, checked_rows)
            if pixel_coords is None:
                self._clear_selection_marks()
                return

        # Update marks in all image viewers
        for viewer in self.jdaviz_app.get_viewers_of_cls('ImvizImageView'):
            try:
                if skycoords is not None:
                    # Convert sky coordinates to pixels for this viewer's reference frame
                    coords = viewer.state.reference_data.coords.world_to_pixel(skycoords)
                    xs, ys = coords[0], coords[1]
                else:
                    # Use pixel coordinates directly (last resort when no sky coords)
                    xs, ys = pixel_coords[0], pixel_coords[1]

                mark = self._get_selection_mark(viewer)
                mark.update_xy(xs, ys)
                mark.visible = True
            except Exception:  # nosec # pragma: no cover
                pass

    def _clear_selection_marks(self):
        """Clear selection highlight marks from all image viewers."""
        for viewer in self.jdaviz_app.get_viewers_of_cls('ImvizImageView'):
            for mark in viewer.figure.marks:
                if isinstance(mark, TableSelectionMark):
                    mark.visible = False

    def _on_restore_toolbar(self, msg={}):
        """Clean up checkbox state when toolbar is restored."""
        super()._on_restore_toolbar(msg)
        self._clear_selection_marks()

    def _on_viewer_removed(self, msg):
        """Clean up selection marks if this table viewer is removed."""
        super()._on_viewer_removed(msg)
        if msg.viewer_id != self.reference_id:
            return

        # Clear selection marks in image viewers when this table viewer is
        # removed (toolbar cleanup is handled generically by NestedJupyterToolbar)
        self._clear_selection_marks()


@viewer_registry("spectral-line-table-viewer", label="Spectral Line Table")
class JdavizSpectralLineTableViewer(JdavizTableViewer):
    """
    Table viewer class for Spectral Line Catalogs. These are catalogs in the
    data collection that contain information specifying the name, wavelength, and
    unit of spectral lines, and enable functionality in the Spectral Lines plugin.

    At the moment, this class does not contain additional functionality beyond
    what is provided by `JdavizTableViewer`, but is in its own class for clarity
    and for the ability to add specialized functionality in the future.
    """
    _data_menu_filter = 'is_spectral_lines_list_table'
    # spectral subsets are meaningful for line lists with a spectral location
    _excluded_subset_types = ('spatial',)
