import os
import time

import numpy as np
from astropy.coordinates import SkyCoord
from astropy import units as u
from echo import delay_callback
from functools import cached_property
from glue.config import viewer_tool
from glue.core import HubListener
from glue.core.component import CategoricalComponent
from glue.core.message import (ComponentReplacedMessage, DataAddComponentMessage,
                               DataRemoveComponentMessage, DataRenameComponentMessage)
from glue.viewers.common.tool import Tool
from glue_jupyter.bqplot.common import tools
from glue_jupyter.bqplot.common.tools import (CheckableTool,
                                              HomeTool, BqplotPanZoomMode,
                                              BqplotPanZoomXMode, BqplotPanZoomYMode,
                                              BqplotRectangleMode, BqplotCircleMode,
                                              BqplotEllipseMode, BqplotCircularAnnulusMode,
                                              BqplotXRangeMode, BqplotYRangeMode,
                                              BqplotSelectionTool)
from glue_jupyter.common.toolbar_vuetify import read_icon
from bqplot.interacts import BrushSelector, BrushIntervalSelector

from jdaviz.core.events import (LineIdentifyMessage, SpectralMarksChangedMessage,
                                CatalogSelectClickEventMessage, FootprintSelectClickEventMessage,
                                FootprintOverlayClickMessage, TableSelectRowClickMessage,
                                SnackbarMessage)
from jdaviz.core.marks import SpectralLine, FootprintOverlay, RegionOverlay
from jdaviz.utils import get_top_layer_index, in_ra_comps, in_dec_comps

__all__ = []

INTERACT_COLOR = "#c75109"
tools.INTERACT_COLOR = INTERACT_COLOR
ICON_DIR = os.path.normpath(os.path.join(os.path.dirname(__file__), '..', 'data', 'icons'))


# Override icons for built-in tools from glue-jupyter
BqplotRectangleMode.icon = os.path.join(ICON_DIR, 'select_xy.svg')
BqplotRectangleMode.show_handles = True
BqplotCircleMode.icon = os.path.join(ICON_DIR, 'select_circle.svg')
BqplotCircleMode.show_handles = True
BqplotEllipseMode.icon = os.path.join(ICON_DIR, 'select_ellipse.svg')
BqplotCircularAnnulusMode.icon = os.path.join(ICON_DIR, 'select_annulus.svg')
BqplotXRangeMode.icon = os.path.join(ICON_DIR, 'select_x.svg')
BqplotYRangeMode.icon = os.path.join(ICON_DIR, 'select_y.svg')


def _get_pixel_coords_from_table(layer, rows=None):
    """
    Get pixel coordinates for rows in a table layer.

    Checks for X/Y column names stored in metadata by the catalog importer.

    Parameters
    ----------
    layer : glue Data
        The table data layer
    rows : array-like, optional
        Row indices to select. If None, returns all rows.

    Returns
    -------
    tuple or None
        (xs, ys) arrays for the selected rows, or None if X/Y columns not found.
    """
    x_comp = None
    y_comp = None

    # Check if the catalog importer stored the X/Y column names in metadata
    x_col_name = layer.meta.get('_jdaviz_loader_x_col')
    y_col_name = layer.meta.get('_jdaviz_loader_y_col')

    if x_col_name and y_col_name:
        # Find the component IDs that match these column names
        for comp_id in layer.component_ids():
            comp_name = str(comp_id)
            if comp_name == x_col_name:
                x_comp = comp_id
            elif comp_name == y_col_name:
                y_comp = comp_id

    if x_comp is None or y_comp is None:
        return None

    try:
        xs = layer.get_component(x_comp).data
        ys = layer.get_component(y_comp).data

        if rows is not None:
            xs = xs[rows]
            ys = ys[rows]

        return (np.atleast_1d(xs), np.atleast_1d(ys))
    except Exception:
        return None


def _get_skycoords_from_table(layer, rows=None):
    """
    Get SkyCoord for rows in a table layer.

    First checks for RA/Dec column names stored in metadata by the catalog importer,
    then falls back to flexible name matching.

    Parameters
    ----------
    layer : glue Data
        The table data layer
    rows : array-like, optional
        Row indices to select. If None, returns all rows.

    Returns
    -------
    SkyCoord or None
        SkyCoord for the selected rows, or None if RA/Dec columns not found.
    """
    ra_comp = None
    dec_comp = None

    # First, check if the catalog importer stored the RA/Dec column names in metadata
    ra_col_name = layer.meta.get('_jdaviz_loader_ra_col')
    dec_col_name = layer.meta.get('_jdaviz_loader_dec_col')

    if ra_col_name and dec_col_name:
        # Find the component IDs that match these column names
        for comp_id in layer.component_ids():
            comp_name = str(comp_id)
            if comp_name == ra_col_name:
                ra_comp = comp_id
            elif comp_name == dec_col_name:
                dec_comp = comp_id

    # Fall back to flexible name matching if metadata not found or columns not matched
    if ra_comp is None or dec_comp is None:
        for comp_id in layer.component_ids():
            comp_name = str(comp_id)
            if in_ra_comps(comp_name) and ra_comp is None:
                ra_comp = comp_id
            elif in_dec_comps(comp_name) and dec_comp is None:
                dec_comp = comp_id

    if ra_comp is None or dec_comp is None:
        return None

    try:
        ras = layer.get_component(ra_comp).data
        decs = layer.get_component(dec_comp).data

        if rows is not None:
            ras = ras[rows]
            decs = decs[rows]

        return SkyCoord(ra=ras * u.deg, dec=decs * u.deg)
    except Exception:
        return None


class _BaseZoomHistory:
    # Mixin for custom zoom tools to be able to save their previous zoom state
    # which is then used by the PrevZoom tool
    keep_visible_in_focus_mode = True

    def save_prev_zoom(self):
        # Cannot use viewer.get_limits() here because viewers from
        # glue-jupyter does not have that method.
        self.viewer._prev_limits = (self.viewer.state.x_min, self.viewer.state.x_max,
                                    self.viewer.state.y_min, self.viewer.state.y_max)


class _MatchedZoomMixin:
    match_axes = ('x', 'y')
    disable_matched_zoom_in_other_viewer = True
    keep_visible_in_focus_mode = False

    def _is_matched_viewer(self, viewer):
        return True

    def _iter_matched_viewers(self, include_self=False):
        for viewer in self.viewer.session.application.viewers:
            if viewer is self.viewer and not include_self:
                continue
            elif self._is_matched_viewer(viewer):
                yield viewer

    def _map_limits(self, from_viewer, to_viewer, limits={}):
        return limits

    @property
    def match_keys(self):
        keys = []
        for ax in self.match_axes:
            keys += [f'{ax}_min', f'{ax}_max']
        return keys

    @cached_property
    def delay_callback_keys(self):
        all_keys = ['x_min', 'x_max', 'y_min', 'y_max',
                    'zoom_center_x', 'zoom_center_y', 'zoom_radius']
        return [k for k in all_keys
                if np.all([hasattr(v.state, k)
                           for v in self._iter_matched_viewers(include_self=True)])]

    def activate(self):
        if self.disable_matched_zoom_in_other_viewer:
            # mapping limits are not guaranteed to roundtrip, so we need to disable
            # any linked tool in the "other" viewer
            for viewer in self._iter_matched_viewers(include_self=False):
                if isinstance(viewer.toolbar.active_tool, _MatchedZoomMixin):
                    viewer.toolbar.active_tool_id = None

        super().activate()
        for k in self.match_keys:
            self.viewer.state.add_callback(k, self.on_limits_change)

        # Trigger a sync so the initial limits match
        self.on_limits_change()

    def deactivate(self):
        for k in self.match_keys:
            self.viewer.state.remove_callback(k, self.on_limits_change)

        super().deactivate()

    def on_limits_change(self, *args):
        # from_lims: limits in the viewer belonging to the tool
        from_lims = {k: getattr(self.viewer.state, k) for k in self.match_keys}
        orig_refdata = self.viewer.state.reference_data
        if hasattr(self.viewer, '_get_fov') and orig_refdata and orig_refdata.coords:
            orig_fov_sky = self.viewer._get_fov(wcs=orig_refdata.coords)
            sky_cen = self.viewer._get_center_skycoord()
        else:
            orig_fov_sky = sky_cen = None

        for viewer in self._iter_matched_viewers(include_self=False):
            # orig_lims: limits in this "matched" viewer
            # to_lims: proposed new limits for this "matched" viewer
            orig_lims = {k: getattr(viewer.state, k) for k in self.match_keys}
            to_lims = self._map_limits(self.viewer, viewer, from_lims)
            matched_refdata = viewer.state.reference_data

            if hasattr(viewer, '_get_fov') and matched_refdata is not None:
                to_fov_sky = viewer._get_fov(wcs=matched_refdata.coords)
            else:
                to_fov_sky = None

            if to_fov_sky is not None and orig_fov_sky is not None:
                old_level = viewer.zoom_level
                viewer.zoom_level = old_level * float(to_fov_sky / orig_fov_sky)
                viewer.center_on(sky_cen)

            elif len(self.match_axes):
                with delay_callback(viewer.state, *self.delay_callback_keys):
                    for ax in self.match_axes:
                        if None in orig_lims.values():
                            orig_range = np.inf
                        else:
                            orig_range = abs(orig_lims.get(f'{ax}_max') -
                                             orig_lims.get(f'{ax}_min'))
                        to_range = abs(to_lims.get(f'{ax}_max') -
                                       to_lims.get(f'{ax}_min'))
                        tol = 1e-6 * min(orig_range, to_range)

                        for k in (f'{ax}_min', f'{ax}_max'):
                            value = to_lims.get(k)
                            orig_value = orig_lims.get(k)

                            if not np.isnan(value) and (orig_value is None or
                                                        abs(value-orig_lims.get(k, np.inf)) > tol):
                                setattr(viewer.state, k, value)
            else:
                # match keys, but not match axes (e.g., zoom_center and zoom_radius)
                with delay_callback(viewer.state, *self.delay_callback_keys):
                    for k in self.match_keys:
                        value = to_lims.get(k)
                        if not np.isnan(value):
                            setattr(viewer.state, k, value)

    def is_visible(self):
        return (len(self.viewer.jdaviz_app._viewer_store) > 1
                and len(list(self._iter_matched_viewers())) > 0)


@viewer_tool
class PrevZoom(Tool, _BaseZoomHistory):
    icon = os.path.join(ICON_DIR, 'zoom_back.svg')
    tool_id = 'jdaviz:prevzoom'
    action_text = 'Previous zoom'
    tool_tip = 'Back to previous zoom level'
    keep_visible_in_focus_mode = False

    def activate(self):
        if self.viewer._prev_limits is None:
            return
        prev_limits = self.viewer._prev_limits
        self.save_prev_zoom()
        with delay_callback(self.viewer.state, 'x_min', 'x_max', 'y_min', 'y_max'):
            self.viewer.state.x_min, self.viewer.state.x_max, self.viewer.state.y_min, self.viewer.state.y_max = prev_limits  # noqa


@viewer_tool
class HomeZoom(HomeTool, _BaseZoomHistory):
    icon = os.path.join(ICON_DIR, 'home.svg')
    tool_id = 'jdaviz:homezoom'
    action_text = 'Reset zoom'
    tool_tip = 'Reset zoom to show all visible data'

    def activate(self):
        self.save_prev_zoom()

        # typical case:
        if not hasattr(self.viewer, 'reset_limits'):
            super().activate()
        else:
            # if the viewer has its own reset_limits method, use it:
            self.viewer.reset_limits()


@viewer_tool
class PanZoom(BqplotPanZoomMode, _BaseZoomHistory):
    icon = os.path.join(ICON_DIR, 'pan.svg')
    tool_id = 'jdaviz:panzoom'

    def activate(self):
        self.save_prev_zoom()
        super().activate()


@viewer_tool
class PanZoomX(BqplotPanZoomXMode, _BaseZoomHistory):
    icon = os.path.join(ICON_DIR, 'pan_x.svg')
    tool_id = 'jdaviz:panzoom_x'
    keep_visible_in_focus_mode = False

    def activate(self):
        self.save_prev_zoom()
        super().activate()


@viewer_tool
class PanZoomY(BqplotPanZoomYMode, _BaseZoomHistory):
    icon = os.path.join(ICON_DIR, 'pan_y.svg')
    tool_id = 'jdaviz:panzoom_y'
    keep_visible_in_focus_mode = False

    def activate(self):
        self.save_prev_zoom()
        super().activate()


class _BaseSelectZoom(BqplotSelectionTool, _BaseZoomHistory):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.reset()

    def _new_interact(self):
        raise NotImplementedError(f"_new_interact not implemented by {self.__class__.__name__}")

    def reset(self):
        if hasattr(self, 'interact'):
            self.interact.close()
        self.interact = self._new_interact()
        self.interact.observe(self.on_brushing, "brushing")

    def on_brushing(self, msg):
        if self.interact.brushing:
            # start drawing a box, don't need to do anything
            return

        self.save_prev_zoom()

        with delay_callback(self.viewer.state, 'x_min', 'x_max', 'y_min', 'y_max'):
            # implement on_update_zoom to act on the applicable interact Selector
            self.on_update_zoom()

        # reset destroys the current interact and replaces with a new one to avoid having
        # the draggable selection
        self.reset()
        # activate automatically activates the new interact so that another zoom is possible
        # until deselecting the zoom tool
        self.activate()


@viewer_tool
class BoxZoom(_BaseSelectZoom):
    icon = os.path.join(ICON_DIR, 'zoom_box.svg')
    tool_id = 'jdaviz:boxzoom'
    action_text = 'Box zoom'
    tool_tip = 'Zoom to a drawn rectangle'

    def _new_interact(self):
        return BrushSelector(x_scale=self.viewer.scale_x,
                             y_scale=self.viewer.scale_y,
                             color=INTERACT_COLOR)

    def on_update_zoom(self):
        if self.interact.selected_x is None or self.interact.selected_y is None:
            # a valid box was not drawn, perhaps just a click with no drag!
            # let's ignore and reset the tool
            return

        new_interact_x = self.get_x_axis_with_aspect_ratio()
        self.viewer.state.y_min, self.viewer.state.y_max = self.interact.selected_y

        # Change the x axis to make sure all y axis values from the box zoom are included
        self.viewer.state.x_min, self.viewer.state.x_max = new_interact_x

    def get_x_axis_with_aspect_ratio(self):
        new_interact_x = self.interact.selected_x
        # If aspect is equal, then we need to preserve that aspect ratio
        # even if the box zoom area does not.
        if self.viewer.state.aspect == "equal":
            fig_axes_ratio = ((self.viewer.state.x_max - self.viewer.state.x_min) /
                              (self.viewer.state.y_max - self.viewer.state.y_min))

            # The value at index of 1 will always be the larger of the two numbers
            x_diff = self.interact.selected_x[1] - self.interact.selected_x[0]
            y_diff = self.interact.selected_y[1] - self.interact.selected_y[0]

            if x_diff < y_diff * fig_axes_ratio:
                x_with_aspect = y_diff * fig_axes_ratio
                x_centre = (self.interact.selected_x[0] + self.interact.selected_x[1]) / 2
                new_interact_x = (x_centre - x_with_aspect / 2, x_centre + x_with_aspect / 2)

        return new_interact_x


@viewer_tool
class XRangeZoom(_BaseSelectZoom):
    icon = os.path.join(ICON_DIR, 'zoom_xrange.svg')
    tool_id = 'jdaviz:xrangezoom'
    action_text = 'Horizontal zoom'
    tool_tip = 'Zoom to a drawn horizontal region'

    def _new_interact(self):
        return BrushIntervalSelector(scale=self.viewer.scale_x,
                                     color=INTERACT_COLOR)

    def on_update_zoom(self):
        if self.interact.selected is None:
            # a valid region was not drawn, perhaps just a click with no drag!
            # let's ignore and reset the tool
            return

        self.viewer.state.x_min, self.viewer.state.x_max = self.interact.selected


@viewer_tool
class YRangeZoom(_BaseSelectZoom):
    icon = os.path.join(ICON_DIR, 'zoom_yrange.svg')
    tool_id = 'jdaviz:yrangezoom'
    action_text = 'Vertical zoom'
    tool_tip = 'Zoom to a drawn vertical region'

    def _new_interact(self):
        return BrushIntervalSelector(orientation='vertical',
                                     scale=self.viewer.scale_y,
                                     color=INTERACT_COLOR)

    def on_update_zoom(self):
        if self.interact.selected is None:
            # a valid region was not drawn, perhaps just a click with no drag!
            # let's ignore and reset the tool
            return

        self.viewer.state.y_min, self.viewer.state.y_max = self.interact.selected


@viewer_tool
class ViewerClone(Tool):
    icon = os.path.join(ICON_DIR, 'viewer_clone')
    tool_id = 'jdaviz:viewer_clone'
    action_text = 'Clone viewer'
    tool_tip = 'Clone this viewer'

    def activate(self):
        self.viewer.clone_viewer()

    def is_visible(self):
        return self.viewer.jdaviz_app.config not in ['specviz', 'specviz2d',
                                                     'cubeviz', 'mosviz',
                                                     'rampviz']


_ICON_VIEWER_POPOUT = os.path.join(ICON_DIR, 'popout.svg')
_ICON_FULLSCREEN = os.path.join(ICON_DIR, 'fullscreen.svg')
_ICON_FULLSCREEN_EXIT = os.path.join(ICON_DIR, 'fullscreen-exit.svg')


@viewer_tool
class ViewerPopout(Tool):
    icon = _ICON_VIEWER_POPOUT
    tool_id = 'jdaviz:viewer_popout'
    action_text = 'Pop out viewer'
    tool_tip = 'Display this viewer in a detached window'
    keep_visible_in_focus_mode = True

    def activate(self):
        from ipywidgets.widgets import widget_serialization

        viewer_item = self.viewer.jdaviz_app._viewer_item_by_id(self.viewer.reference_id)
        viewer_window = widget_serialization['from_json'](viewer_item['widget'], None)
        viewer_window.show(loc='popout')


@viewer_tool
class ViewerFocusToggle(Tool):
    icon = _ICON_FULLSCREEN
    tool_id = 'jdaviz:viewer_focus_toggle'
    action_text = 'Toggle focus mode'
    tool_tip = 'Expand this viewer to fill the app (toggle focus mode)'
    keep_visible_in_focus_mode = True

    def __init__(self, viewer=None):
        super().__init__(viewer)
        from glue_jupyter.common.toolbar_vuetify import read_icon
        self._img_fullscreen = read_icon(_ICON_FULLSCREEN, 'svg+xml')
        self._img_fullscreen_exit = read_icon(_ICON_FULLSCREEN_EXIT, 'svg+xml')
        viewer.jdaviz_app.state.add_callback('focus_viewer', self._on_focus_viewer_changed)

    def _on_focus_viewer_changed(self, focus_viewer):
        toolbar = getattr(self.viewer, 'toolbar', None)
        if toolbar is None or self.tool_id not in getattr(toolbar, 'tools_data', {}):
            return
        in_focus = focus_viewer == getattr(self.viewer, 'reference', None)
        toolbar.tools_data = {
            **toolbar.tools_data,
            self.tool_id: {
                **toolbar.tools_data[self.tool_id],
                'img': self._img_fullscreen_exit if in_focus else self._img_fullscreen,
                'tooltip': ('Exit focus mode' if in_focus
                            else 'Expand this viewer to fill the app (focus mode)'),
            }
        }

    def activate(self):
        self.viewer.toggle_focus_mode()


@viewer_tool
class TableRowSelect(CheckableTool, HubListener):
    """Default tool for the table viewer when data-association columns are present.

    When active the table shows single-selection checkboxes to
    the left of each row which dictate the "active row" and replace visible
    data in non-table viewers.
    """
    icon = os.path.join(ICON_DIR, 'selection.svg')
    tool_id = 'jdaviz:table_row_select'
    action_text = 'Select row'
    tool_tip = 'Select the active row controlling visible data in all viewers'

    # the row needs to be stored internally as the other row-selection tools
    # make use of the same checkbox UI
    _saved_row = None

    def activate(self):
        self.viewer.widget_table.selection_enabled = True
        # Guard against duplicate observers if the tool is re-activated
        try:
            self.viewer.widget_table.unobserve(self._on_checked_changed, names=['checked'])
        except ValueError:
            pass
        # Restore the internally stored active row
        saved = getattr(self.viewer, '_table_row_select_saved_row', None)
        if saved is not None:
            self.viewer.widget_table.checked = [saved]
            self.viewer._table_row_select_saved_row = None
        self.viewer.widget_table.observe(self._on_checked_changed, names=['checked'])

    def deactivate(self):
        checked = self.viewer.widget_table.checked
        if len(checked) == 1:
            self.viewer._table_row_select_saved_row = checked[0]
        try:
            self.viewer.widget_table.unobserve(self._on_checked_changed, names=['checked'])
        except ValueError:
            pass
        self.viewer.widget_table.selection_enabled = False

    def _on_checked_changed(self, change):
        new_checked = change['new']
        old_checked = change['old']
        if len(new_checked) <= 1:
            return
        # Enforce single selection (radio-button behavior)
        new_rows = [r for r in new_checked if r not in old_checked]
        single = new_rows[-1] if new_rows else new_checked[-1]
        self.viewer.widget_table.checked = [single]

    def is_visible(self):
        if not getattr(self.viewer.jdaviz_app.state, 'dev_mos_loader', False):
            return False
        if not hasattr(self.viewer, 'widget_table'):
            return False
        data = getattr(self.viewer.widget_table, 'data', None)
        if data is None:
            return False
        return '_viewer_data_columns' in (getattr(data, 'meta', {}) or {})


class _BaseTableSelectionTool(Tool):
    """
    Base class for table tools that enable row selection checkboxes and swap the toolbar.

    Subclasses should define:
    - icon, tool_id, action_text, tool_tip
    - override_tools: list of tool IDs to show in the custom toolbar
    - override_title: title for the custom toolbar
    - image_viewer_override_tools: tools to show in image viewer toolbars when this tool is active
    """
    override_tools = []  # define in subclass
    override_title = ''  # define in subclass
    # Tools to show in image viewer toolbars when this tool is activated
    image_viewer_override_tools = [
        ['jdaviz:homezoom'],
        ['jdaviz:boxzoom'],
        ['jdaviz:imagepanzoom'],
        ['jdaviz:select_table_row']
    ]

    def _get_image_viewers(self):
        """Get list of image viewers."""
        return list(self.viewer.jdaviz_app.get_viewers_of_cls('ImvizImageView'))

    def get_custom_widgets(self):
        """
        Override in subclass to return list of custom widget dicts for the toolbar.
        Currently only implemented for dropdowns, but could be extended in the future.
        Each dict should have: 'label', 'items' (list of {'label', 'value'}),
        'selected', 'multiselect'
        """
        return None

    def activate(self):
        # Override toolbar to show custom tools.
        # Pass callback for dynamic widget updates (e.g., when viewers are added/removed)
        custom_widgets = self.get_custom_widgets()
        custom_widgets_callback = self.get_custom_widgets if custom_widgets else None
        self.viewer.toolbar.override_tools(
            self.override_tools,
            self.override_title,
            custom_widgets=custom_widgets,
            custom_widgets_callback=custom_widgets_callback
        )

        # Show checkboxes AFTER override_tools so that any previously active default
        # tool's deactivate() (e.g. TableRowSelect) does not reset selection_enabled.
        self.viewer.widget_table.selection_enabled = True

        # Also override toolbars in all image viewers
        for image_viewer in self._get_image_viewers():
            # Set the table viewer ID on the select_table_row tool so it knows
            # which table viewer to send the message to
            image_viewer.toolbar.override_tools(
                self.image_viewer_override_tools,
                self.override_title,
                active_tool='jdaviz:select_table_row'
            )
            # Configure the select_table_row tool with this table viewer's ID
            # for now we'll hardcode this, but could generalize if there are cases
            # where we want other default tools in the future
            if 'jdaviz:select_table_row' in image_viewer.toolbar.tools:
                tool = image_viewer.toolbar.tools['jdaviz:select_table_row']
                tool._table_viewer_id = self.viewer.reference_id


class _BaseTableApplyTool(Tool):
    """
    Base class for table tools that apply an action and restore the toolbar.

    Subclasses should define:
    - icon, tool_id, action_text, tool_tip (as usual for tools)
    - on_apply(selected_rows): method to perform the action (only called if rows are selected)
    """

    def on_apply(self, selected_rows):
        """Override in subclass to perform the action with the selected rows."""
        pass

    def activate(self):
        selected_rows = self.viewer.widget_table.checked

        if len(selected_rows):
            self.on_apply(selected_rows)

        # Restore toolbar (all_viewers=True to also restore image viewer toolbars).
        self.viewer.toolbar.restore_tools(all_viewers=True)

        # Some table updates during apply can restore the upstream widget default
        # (selection_enabled=True). Keep checkboxes shown only when the active
        # tool explicitly opts in to owning row-selection checkboxes.
        active_tool = getattr(self.viewer.toolbar, 'active_tool', None)
        self.viewer.widget_table.selection_enabled = bool(
            active_tool and isinstance(active_tool, (_BaseTableSelectionTool, TableRowSelect))
        )


@viewer_tool
class TableHighlightSelected(_BaseTableSelectionTool):
    icon = os.path.join(ICON_DIR, 'table-eye.svg')
    tool_id = 'jdaviz:table_highlight_selected'
    action_text = 'Highlight selected'
    tool_tip = 'Enable row selection mode to highlight checked entries in image viewers'
    override_tools = []  # just the close button
    override_title = 'Table Highlight Selection'

    def _get_image_viewers(self):
        """Get list of image viewers that can show highlights."""
        return list(self.viewer.jdaviz_app.get_viewers_of_cls('ImvizImageView'))

    def is_visible(self):
        if self.viewer.jdaviz_app.config != 'deconfigged':
            return False
        if not len(self._get_image_viewers()):
            return False
        if not hasattr(self.viewer, 'widget_table'):
            return False
        return True


@viewer_tool
class TableSubset(_BaseTableSelectionTool):
    icon = os.path.join(ICON_DIR, 'table_subset.svg')
    tool_id = 'jdaviz:table_subset'
    action_text = 'Create or edit table subset'
    tool_tip = 'Check rows to create a subset or edit the selected table subset'
    override_tools = ['jdaviz:table_apply_subset']
    override_title = 'Table Subset Selection'

    def activate(self):
        draft = self.viewer._prepare_table_subset()
        if draft is None:
            return
        self.override_title = draft['title']
        super().activate()
        # Toolbar rebuilding deactivates the active-row tool first. Only then
        # initialize membership, without inheriting another tool's checked rows.
        self.viewer._table_subset_draft = draft
        self.viewer._table_subset_tool_open = True
        self.viewer.widget_table.checked = draft['rows'].tolist()

    def is_visible(self):
        if self.viewer.jdaviz_app.config != 'deconfigged':
            return False
        if not hasattr(self.viewer, 'widget_table'):
            return False
        return True


@viewer_tool
class TableApplySubset(_BaseTableApplyTool):
    icon = os.path.join(ICON_DIR, 'check.svg')
    tool_id = 'jdaviz:table_apply_subset'
    action_text = 'Apply subset'
    tool_tip = 'Save the subset membership from the currently checked table rows'

    def activate(self):
        # Unlike zoom or new-subset creation, membership editing must accept
        # an empty list so that the last member can be removed.
        self.viewer._apply_table_subset()
        super().activate()
        self.viewer.widget_table.selection_enabled = False

    def is_visible(self):
        if self.viewer.jdaviz_app.config != 'deconfigged':
            return False
        if not hasattr(self.viewer, 'widget_table'):
            return False
        return True

    def disabled_msg(self):
        draft = self.viewer._table_subset_draft
        if draft is not None and draft['target'] is not None:
            return ''
        if not len(self.viewer.widget_table.checked):
            return 'Select rows to create subset'
        return ''


@viewer_tool
class TableZoomToSelected(_BaseTableSelectionTool):
    icon = os.path.join(ICON_DIR, 'table_zoom_to_selected.svg')
    tool_id = 'jdaviz:table_zoom_to_selected'
    action_text = 'Zoom to selected'
    tool_tip = 'Enable row selection mode to zoom all applicable viewers to checked entries'
    override_tools = ['jdaviz:table_apply_zoom']
    override_title = 'Table Zoom Selection'

    def _get_image_viewers(self):
        """Get list of image viewers that can be zoomed."""
        return list(self.viewer.jdaviz_app.get_viewers_of_cls('ImvizImageView'))

    def get_custom_widgets(self):
        """Return viewer selector widget configuration."""
        image_viewers = self._get_image_viewers()
        if not image_viewers:
            return None

        # Build items list from available image viewers
        items = [
            {'label': v.reference_id, 'value': v.reference_id}
            for v in image_viewers
        ]
        # Default to all viewers selected
        selected = [v.reference_id for v in image_viewers]

        return [{
            'label': 'Viewers',
            'items': items,
            'selected': selected,
            'multiselect': True
        }]

    def is_visible(self):
        if self.viewer.jdaviz_app.config != 'deconfigged':
            return False
        if not len(self._get_image_viewers()):
            return False
        if not hasattr(self.viewer, 'widget_table'):
            return False
        return True


@viewer_tool
class TableApplyZoom(_BaseTableApplyTool):
    icon = os.path.join(ICON_DIR, 'check.svg')
    tool_id = 'jdaviz:table_apply_zoom'
    action_text = 'Apply zoom'
    tool_tip = 'Zoom all applicable viewers to the currently checked table rows'

    def on_apply(self, selected_rows):
        layer = self.viewer.layers[0].layer

        # Get sky coordinates for WCS-accurate placement across different images.
        # Pixel coordinates from the catalog are in the catalog's original image frame,
        # which may differ from the viewer's reference data frame.
        skycoords = _get_skycoords_from_table(layer, selected_rows)
        pixel_coords_from_table = None

        if skycoords is None:
            # Fall back to pixel coordinates only if no sky coordinates available
            pixel_coords_from_table = _get_pixel_coords_from_table(layer, selected_rows)
            if pixel_coords_from_table is None:
                return

        # Get the selected viewer IDs from the custom widget
        if len(self.viewer.toolbar.custom_widget_selected) > 0:
            selected_viewer_ids = self.viewer.toolbar.custom_widget_selected[0]
        else:
            # no selected viewers, do nothing
            return

        for viewer in self.viewer.jdaviz_app.get_viewers_of_cls('ImvizImageView'):
            # Skip viewers not in the selection (if selection exists)
            if viewer.reference_id not in selected_viewer_ids:
                continue

            i_top = get_top_layer_index(viewer)
            if i_top is None:
                continue
            image = viewer.layers[i_top].layer

            # Determine pixel coordinates based on what's available
            xs, ys = None, None

            if skycoords is not None:
                # Convert sky coordinates to pixel in the image's coordinate frame
                if hasattr(image, 'coords') and image.coords is not None:
                    pixel_coords = image.coords.world_to_pixel(skycoords)
                    xs, ys = np.atleast_1d(pixel_coords[0]), np.atleast_1d(pixel_coords[1])
            elif pixel_coords_from_table is not None:
                # Use pixel coordinates directly (last resort when no sky coords)
                xs, ys = pixel_coords_from_table

            if xs is None or ys is None:
                continue

            # Filter out NaN values
            valid = np.isfinite(xs) & np.isfinite(ys)
            if not np.any(valid):
                continue
            xs, ys = xs[valid], ys[valid]

            # Calculate center in top layer coordinates
            x_center = 0.5 * (np.min(xs) + np.max(xs))
            y_center = 0.5 * (np.min(ys) + np.max(ys))

            # Calculate radius as max distance from center to any point
            # This ensures all points are visible
            distances = np.sqrt((xs - x_center)**2 + (ys - y_center)**2)
            radius = np.max(distances) if len(distances) > 0 else 0

            # For single point or very close points, use a minimum radius
            if radius < 20:
                radius = 20

            # Add 20% padding
            radius *= 1.2

            # Center on the middle point (in top layer coordinates)
            viewer.center_on((x_center, y_center))

            # Now convert center and radius to reference data coordinates for zoom
            # Get center in reference data coordinates
            ref_center = viewer._get_real_xy(image, x_center, y_center, reverse=True)

            # Get a point at the edge to determine radius in reference coordinates
            # We need to check both x and y directions in case of rotation/scale differences
            ref_x_edge = viewer._get_real_xy(image, x_center + radius, y_center, reverse=True)
            ref_y_edge = viewer._get_real_xy(image, x_center, y_center + radius, reverse=True)

            # Calculate effective radius in reference coordinates
            ref_radius_x = abs(ref_x_edge[0] - ref_center[0])
            ref_radius_y = abs(ref_y_edge[1] - ref_center[1])
            ref_radius = max(ref_radius_x, ref_radius_y)

            # Set Y limits (most displays are wider, so fit Y first)
            # Then _adjust_limits_aspect will expand X as needed
            new_y_min = ref_center[1] - ref_radius
            new_y_max = ref_center[1] + ref_radius

            with delay_callback(viewer.state, 'x_min', 'x_max', 'y_min', 'y_max'):
                viewer.state.y_min = new_y_min
                viewer.state.y_max = new_y_max
            viewer.state._adjust_limits_aspect()

    def is_visible(self):
        if self.viewer.jdaviz_app.config != 'deconfigged':
            return False
        if not len(self.viewer.jdaviz_app.get_viewers_of_cls('ImvizImageView')):
            return False
        if not hasattr(self.viewer, 'widget_table'):
            return False
        return True

    def disabled_msg(self):
        if not len(self.viewer.widget_table.checked):
            return 'Select rows to zoom'
        return ''


@viewer_tool
class TableAddColumn(Tool):
    icon = os.path.join(ICON_DIR, 'table-column-plus-after.svg')
    tool_id = 'jdaviz:table_add_column'
    action_text = 'Add column'
    tool_tip = 'Add a new empty column to the table data'
    keep_visible_in_focus_mode = True

    def activate(self):
        self.viewer.toolbar.override_tools(
            ['jdaviz:table_apply_add_column'],
            'Add Column',
            custom_widgets=[
                {'type': 'text', 'label': 'Column Name', 'selected': ''},
                {'type': 'select', 'label': 'Data Type',
                 'items': [{'label': 'Float', 'value': 'float'},
                           {'label': 'String', 'value': 'string'}],
                 'selected': 'float'},
                {'type': 'text', 'label': 'Value', 'selected': ''},
            ],
        )

    def is_visible(self):
        if self.viewer.jdaviz_app.config != 'deconfigged':
            return False
        if not hasattr(self.viewer, 'widget_table'):
            return False
        return True


@viewer_tool
class TableApplyAddColumn(Tool):
    icon = os.path.join(ICON_DIR, 'check.svg')
    tool_id = 'jdaviz:table_apply_add_column'
    action_text = 'Apply add column'
    tool_tip = 'Add a new column with the given name to all table data entries'
    keep_visible_in_focus_mode = True

    def activate(self):
        selected = self.viewer.toolbar.custom_widget_selected
        column_name = (selected[0] or '').strip() if len(selected) > 0 else ''
        dtype = selected[1] if len(selected) > 1 else 'float'
        fill_str = (selected[2] or '').strip() if len(selected) > 2 else ''
        truncated = False

        try:
            if not column_name:
                raise ValueError('Enter a column name.')
            if dtype == 'float':
                try:
                    fill_value = float(fill_str) if fill_str else np.nan
                except ValueError:
                    raise ValueError('Enter a valid float fill value.') from None
                data = np.full(self.viewer.widget_table.data.size, fill_value)
            elif dtype == 'string':
                if len(fill_str) > 32:
                    fill_str = fill_str[:32]
                    truncated = True
                # Prevent Glue from auto-converting numeric-looking strings to numbers.
                data = CategoricalComponent(
                    np.full(self.viewer.widget_table.data.size, fill_str, dtype='U32'))
            else:
                raise ValueError(f'Unsupported column data type: {dtype}')
            self.viewer.add_column(column_name, data=data)
        except ValueError as exc:
            self.viewer.session.hub.broadcast(
                SnackbarMessage(str(exc), color='error', sender=self))
            return

        if truncated:
            self.viewer.session.hub.broadcast(SnackbarMessage(
                'String fill value was truncated to 32 characters.',
                color='warning', sender=self))
        self.viewer.toolbar.restore_tools()

    def is_visible(self):
        if self.viewer.jdaviz_app.config != 'deconfigged':
            return False
        if not hasattr(self.viewer, 'widget_table'):
            return False
        return True


@viewer_tool
class TableColumnsVisible(Tool, HubListener):
    icon = os.path.join(ICON_DIR, 'table-columns-visible.svg')
    tool_id = 'jdaviz:table_columns_visible'
    action_text = 'Visible columns'
    tool_tip = 'Select which columns are visible in the table'
    keep_visible_in_focus_mode = True
    _override_title = 'Visible Columns'

    def _get_components(self):
        data = getattr(getattr(self.viewer, 'widget_table', None), 'data', None)
        if data is None:
            return []
        components = list(data.main_components) + list(data.derived_components)
        if not getattr(self.viewer.jdaviz_app.state, 'dev_mos_loader', False):
            assoc_columns = set(data.meta.get('_viewer_data_columns') or {})
            components = [component for component in components
                          if str(component) not in assoc_columns]
        return components

    def _build_custom_widgets(self):
        components = self._get_components()
        # ComponentIDs override __eq__, so compare by string name throughout
        hidden_names = [str(c) for c in getattr(self.viewer.state, 'hidden_components', [])]
        return [{'type': 'select', 'label': 'Visible Columns',
                 'items': [{'label': str(c), 'value': str(c)} for c in components],
                 'selected': [str(c) for c in components if str(c) not in hidden_names],
                 'multiselect': True, 'max_chips': 3, 'sync_to_state': True}]

    def _refresh_widget(self):
        toolbar = getattr(self.viewer, 'toolbar', None)
        if toolbar is None or toolbar.tool_override_mode != self._override_title:
            return
        widgets = self._build_custom_widgets()
        toolbar.custom_widget_items = widgets
        toolbar.custom_widget_selected = [widget.get('selected') for widget in widgets]

    def _on_state_changed(self, *args):
        self._refresh_widget()

    def _on_component_changed(self, msg):
        data = getattr(getattr(self.viewer, 'widget_table', None), 'data', None)
        if msg.sender is data or getattr(msg.sender, 'parent', None) is data:
            self._refresh_widget()

    def _on_selection_changed(self, new_selected):
        if not len(new_selected):
            return
        visible_names = set(new_selected[0])
        if not len(visible_names):
            # at least one column must remain visible
            self._refresh_widget()
            return
        self.viewer.state.hidden_components = [c for c in self._get_components()
                                               if str(c) not in visible_names]

    def activate(self):
        self.viewer.toolbar.override_tools(
            [],  # no extra tool buttons - just close
            self._override_title,
            custom_widgets=self._build_custom_widgets(),
            custom_widgets_callback=self._build_custom_widgets,
            selection_callback=self._on_selection_changed,
        )
        self.viewer.state.add_callback('hidden_components', self._on_state_changed)
        widget_table = self.viewer.widget_table
        widget_table.observe(self._on_state_changed,
                             names=['header_renamed', 'header_deleted'])
        hub = self.viewer.session.hub
        component_messages = (ComponentReplacedMessage, DataAddComponentMessage,
                              DataRemoveComponentMessage, DataRenameComponentMessage)
        for message in component_messages:
            hub.subscribe(self, message, handler=self._on_component_changed)

        def _cleanup():
            try:
                self.viewer.state.remove_callback('hidden_components', self._on_state_changed)
            except Exception:  # nosec
                pass
            widget_table.unobserve(self._on_state_changed,
                                   names=['header_renamed', 'header_deleted'])
            for message in component_messages:
                hub.unsubscribe(self, message)

        self.viewer.toolbar._pre_clear_callback = _cleanup

    def is_visible(self):
        return len(self._get_components()) > 0


@viewer_tool
class SafeClickCallbackTool(CheckableTool):
    """Base class for tools that register a click callback on activate."""

    click_events = ['click']

    def __init__(self, viewer, **kwargs):
        super().__init__(viewer, **kwargs)
        self._mouse_callback_active = False

    def _before_activate(self):
        """Optional hook for subclasses to prepare state before registration."""
        return

    def activate(self):
        self._before_activate()
        if not self._mouse_callback_active:
            self.viewer.add_event_callback(self.on_mouse_event,
                                           events=self.click_events)
            self._mouse_callback_active = True

    def deactivate(self):
        if self._mouse_callback_active:
            try:
                self.viewer.remove_event_callback(self.on_mouse_event)
            except KeyError:
                # Can occur if state changes trigger redundant deactivation.
                pass
            self._mouse_callback_active = False


@viewer_tool
class SelectLine(SafeClickCallbackTool, HubListener):
    icon = os.path.join(ICON_DIR, 'line_select.svg')
    tool_id = 'jdaviz:selectline'
    action_text = 'Select/identify spectral line'
    tool_tip = 'Select/identify spectral line'

    def __init__(self, viewer, **kwargs):
        super().__init__(viewer, **kwargs)
        self.line_marks = []
        self.line_names = []

        self.viewer.session.hub.subscribe(self, SpectralMarksChangedMessage,
                                          handler=self._on_plotted_lines_changed)

    def _before_activate(self):
        # ensure self.line_marks is populated
        self.viewer._broadcast_plotted_lines()

    def _on_plotted_lines_changed(self, msg):
        self.line_marks = msg.marks
        self.line_names = msg.names_rest

    def on_mouse_event(self, data):
        # yes this would be avoid a list-comprehension by putting in
        # _on_plotted_lines_changed, but by leaving it here, we let
        # the marks worry about unit conversions
        lines_x = np.array([mark.obs_value for mark in self.line_marks])
        if not len(lines_x):
            return
        ind = np.argmin(abs(lines_x - data['domain']['x']))
        # find line closest to mouse position and transmit event
        msg = LineIdentifyMessage(self.line_names[ind], sender=self)
        self.viewer.session.hub.broadcast(msg)

    def is_visible(self):
        return len([m for m in self.viewer.figure.marks if isinstance(m, SpectralLine)]) > 0


@viewer_tool
class SelectCatalogMark(SafeClickCallbackTool, HubListener):
    icon = os.path.join(ICON_DIR, 'catalog_select.svg')
    tool_id = 'jdaviz:selectcatalog'
    action_text = 'Select/identify source from catalog'
    tool_tip = 'Select/identify source from catalog'

    def __init__(self, viewer, **kwargs):
        super().__init__(viewer, **kwargs)
        self.xs = []
        self.ys = []

    def on_mouse_event(self, data):
        msg = CatalogSelectClickEventMessage(data['domain']['x'], data['domain']['y'], sender=self)
        self.viewer.session.hub.broadcast(msg)

    def is_visible(self):
        # NOTE: this assumes Catalogs._marker_name remains fixed at the default of 'catalog_results'
        return 'catalog_results' in [dci.label for dci in self.viewer.jdaviz_app.data_collection]


@viewer_tool
class SelectTableRow(SafeClickCallbackTool, HubListener):
    """Tool for selecting/toggling the closest table row from an image viewer click."""
    icon = os.path.join(ICON_DIR, 'catalog_select.svg')
    tool_id = 'jdaviz:select_table_row'
    action_text = 'Select/toggle table row'
    tool_tip = 'Click to select/toggle the closest table row'

    # This will be set when the tool is activated via override_tools
    _table_viewer_id = None

    def on_mouse_event(self, data):
        if self._table_viewer_id is None:
            return
        msg = TableSelectRowClickMessage(
            data['domain']['x'],
            data['domain']['y'],
            self._table_viewer_id,
            sender=self
        )
        self.viewer.session.hub.broadcast(msg)


@viewer_tool
class SelectFootprintOverlay(SafeClickCallbackTool, HubListener):
    icon = os.path.join(ICON_DIR, 'footprint_select.svg')
    tool_id = 'jdaviz:selectfootprint'
    action_text = 'Select/identify overlay'
    tool_tip = 'Select/identify overlay'

    def on_mouse_event(self, data):
        msg = FootprintSelectClickEventMessage(data, sender=self)
        self.viewer.session.hub.broadcast(msg)

    def is_visible(self):
        return any(
            isinstance(m, FootprintOverlay) and m.visible
            for m in self.viewer.figure.marks
            )


@viewer_tool
class SkewerSelectRegion(SafeClickCallbackTool, HubListener):
    icon = os.path.join(ICON_DIR, 'skewer_select.svg')
    tool_id = 'jdaviz:skewerregion'
    action_text = 'Select all footprints that contain the click coordinate'
    tool_tip = 'Skewer selection: selects all footprints containing the click coordinate'

    def on_mouse_event(self, data):
        msg = FootprintOverlayClickMessage(data, mode="skewer", sender=self)
        self.viewer.session.hub.broadcast(msg)

    def is_visible(self):
        return any(isinstance(m, RegionOverlay) and m.visible
                   for m in self.viewer.figure.marks)


@viewer_tool
class SelectRegionOverlay(SafeClickCallbackTool, HubListener):
    icon = os.path.join(ICON_DIR, 'footprint_select.svg')
    tool_id = 'jdaviz:selectregion'
    action_text = 'Select the footprint with the nearest edge'
    tool_tip = 'Nearest edge selection: select the footprint with the nearest edge to the click coordinate'  # noqa: E501

    def on_mouse_event(self, data):
        msg = FootprintOverlayClickMessage(data, mode="nearest", sender=self)
        self.viewer.session.hub.broadcast(msg)

    def is_visible(self):
        return any(
            isinstance(m, RegionOverlay) and m.visible
            for m in self.viewer.figure.marks
            )


@viewer_tool
class StretchBounds(CheckableTool):
    icon = os.path.join(ICON_DIR, 'stretch_bounds.svg')
    tool_id = 'jdaviz:stretch_bounds'
    action_text = 'Set Stretch VMin and VMax'
    tool_tip = 'Set closest stretch bound (VMin/VMax) with click or click+drag'

    def __init__(self, viewer, **kwargs):
        self._time_last = 0
        super().__init__(viewer, **kwargs)

    def activate(self):
        self.viewer.add_event_callback(self.on_mouse_event,
                                       events=['dragmove', 'click'])
        for mark in self.viewer.figure.marks:
            if np.any([x in mark.labels for x in ('vmin', 'vmax', 'stretch_knots')]):
                mark.colors = ["#c75d2c"]

    def deactivate(self):
        self.viewer.remove_event_callback(self.on_mouse_event)
        for mark in self.viewer.figure.marks:
            if np.any([x in mark.labels for x in ('vmin', 'vmax', 'stretch_knots')]):
                mark.colors = ["#007BA1"]

    def on_mouse_event(self, data):
        if (time.time() - self._time_last) <= 0.02:
            # throttle to 200ms
            return

        # Mouse event coordinates
        event_x = data['domain']['x']
        event_y = data['domain']['y']

        x_min, x_max = self.viewer.state.x_min, self.viewer.state.x_max
        y_min, y_max = self.viewer.state.y_min, self.viewer.state.y_max

        current_bounds = [self.viewer._plugin.stretch_vmin_value,
                          self.viewer._plugin.stretch_vmax_value]

        vmin_normalized = (current_bounds[0] - x_min) / (x_max - x_min)
        vmax_normalized = (current_bounds[1] - x_min) / (x_max - x_min)
        event_x_normalized = (event_x - x_min) / (x_max - x_min)

        distances_to_bounds_normalized = [abs(vmin_normalized - event_x_normalized), abs(vmax_normalized - event_x_normalized)]  # noqa
        closest_bound_index = np.argmin(distances_to_bounds_normalized)
        closest_bound_distance = distances_to_bounds_normalized[closest_bound_index]

        stretch_type = self.viewer._plugin.stretch_function_value
        if stretch_type == 'spline':
            # Retrieve current knots and bounds
            # knots_x is in units of the x-axis (pixel value)
            knots_x = self.viewer._plot.marks['stretch_knots'].x
            # knots_y is in units of the (hidden) normalized y-axis from 0 to 1
            knots_y = self.viewer._plot.marks['stretch_knots'].y

            # event_y is in units of the y-axis (density),
            # so we need to rescale event_y to the same units as knots_y
            event_y_normalized = (event_y - y_min) / (y_max - y_min)
            # Drop event if the event coordinate are out of bounds
            if not 0 <= event_y_normalized <= 0.9:
                return

            # Distance from mouse position to each knot, normalized to viewer axes size
            distances_to_knots = np.sqrt(((knots_x - event_x) / (x_max - x_min)) ** 2 +
                                         ((knots_y - event_y_normalized)) ** 2)

            # we don't consider the first or last knot
            # as those should remain anchored to 0 and 1, respectively
            knot_index_by_dist = np.argsort(distances_to_knots[1:-1]) + 1
            closest_knot_index = knot_index_by_dist[0]
            closest_knot_distance = distances_to_knots[closest_knot_index]

            radius_threshold = 0.1
            x_distance_threshold = 0.1
            if closest_knot_distance > radius_threshold and closest_bound_distance > x_distance_threshold:  # noqa
                return
            if closest_knot_distance < radius_threshold:
                if distances_to_knots[knot_index_by_dist[1]] < radius_threshold:
                    # don't allow knots getting too close to each other
                    return
                if knots_x[closest_knot_index-1] >= event_x or knots_x[closest_knot_index+1] <= event_x:  # noqa
                    return
                # knots_x and event_x are in units of the x-axis (pixel value)
                knots_x[closest_knot_index] = event_x
                # knots_y and event_y_data_units are in units of the y-axis (density)
                knots_y[closest_knot_index] = event_y_normalized
                # knot_x now needs to be mapped from the x-axis to the range 0-1
                # that the stretch class expects (where 0
                # corresponds to vmin and 1 to vmax)
                stretch_x = (knots_x - current_bounds[0]) / (current_bounds[1] - current_bounds[0])   # noqa
                stretch_y = knots_y / 0.9
                self.viewer._plugin.stretch_params_value = {'knots': (stretch_x.tolist(), stretch_y.tolist())}  # noqa
            else:
                if closest_bound_distance > x_distance_threshold:
                    return
                att_names = ["stretch_vmin_value", "stretch_vmax_value"][closest_bound_index]
                setattr(self.viewer._plugin, att_names, event_x)
        else:
            att_names = ["stretch_vmin_value", "stretch_vmax_value"][closest_bound_index]
            setattr(self.viewer._plugin, att_names, event_x)

        self._time_last = time.time()


@viewer_tool
class SinglePixelRegion(CheckableTool):

    icon = os.path.join(ICON_DIR, 'select_single_pixel.svg')
    tool_id = 'jdaviz:singlepixelregion'
    action_text = 'Create single-pixel spatial region'
    tool_tip = 'Define a single-pixel spatial region of interest'

    def activate(self):
        # This is copied from glue-jupyter's BqplotSelectionTool (but we don't inherit
        # from that because that in turn inherits from InteractCheckableTool which requires
        # setting self.interact)
        if self.viewer.session.application.get_setting('new_subset_on_selection_tool_change'):
            self.viewer.session.edit_subset_mode.edit_subset = None

        self.viewer.add_event_callback(self.on_mouse_event, events=['click'])

    def deactivate(self):
        self.viewer.remove_event_callback(self.on_mouse_event)

    def on_mouse_event(self, data):
        # Extract data coordinates - these are pixels in the reference image.
        # NOTE: We always use the reference image pixel coordinates because
        # Subset is defined w.r.t. reference image.
        x = data['domain']['x']
        y = data['domain']['y']

        if data['altKey'] is True:
            reg = self.get_subset(x, y, as_roi=False)
            self.viewer.jdaviz_app.get_tray_item_from_name('g-subset-tools').combination_mode.selected = 'new'  # noqa
            self.viewer.jdaviz_app.get_tray_item_from_name('g-subset-tools').import_region(
                reg, return_bad_regions=True)
            self.viewer.jdaviz_app.get_tray_item_from_name('g-subset-tools').combination_mode.selected = 'replace'  # noqa

        else:
            roi = self.get_subset(x, y, as_roi=True)
            self.viewer.apply_roi(roi)

    def get_subset(self, x, y, as_roi=False):
        from regions import RectanglePixelRegion, PixCoord
        x, y = np.rint([x, y])  # Center on nearest pixel
        reg = RectanglePixelRegion(center=PixCoord(x=x, y=y), width=1, height=1)

        if as_roi:
            from jdaviz.core.region_translators import regions2roi
            roi = regions2roi(reg)
            return roi

        return reg


def _count_visible_image_layers(viewer):
    """Return the number of visible, non-subset image layers in *viewer*."""
    from jdaviz.utils import layer_is_image_data
    from glue.core.subset_group import GroupedSubset
    try:
        return sum(
            1 for lyr in viewer.state.layers
            if lyr.visible and layer_is_image_data(lyr.layer)
            and not isinstance(lyr.layer, GroupedSubset)
        )
    except Exception:  # nosec
        return 0


class _BaseTopImageLyrLool(Tool):
    """
    Base class for image-viewer tools that show a toolbar-override widget.
    """
    keep_visible_in_focus_mode = True
    _override_title = ''
    _layer_state_property = ''
    _current_observed_layer = None
    # Tooltip template with a ``{layer_ref}`` placeholder that resolves to
    # "the image layer" (single layer) or "the top visible image layer"
    # (multiple layers).  Subclasses should set this instead of ``tool_tip``.
    _tool_tip_template = ''

    def _n_visible_image_layers(self):
        """Count visible, non-subset image layers in the viewer."""
        return _count_visible_image_layers(self.viewer)

    def get_tooltip(self):
        """Hook for ``NestedJupyterToolbar._update_tool_visibilities``.

        Returns a tooltip that says "the image layer" when there is only one
        visible image layer and "the top visible image layer" when there are
        multiple, or *None* to keep the existing tooltip.
        """
        if not self._tool_tip_template:
            return None
        try:
            n = self._n_visible_image_layers()
        except Exception:  # nosec
            return None
        layer_ref = 'the image layer' if n <= 1 else 'the top visible image layer'
        return self._tool_tip_template.format(layer_ref=layer_ref)

    def _get_top_layer_state(self):
        """Return the top visible image layer state by z-order, or None.

        Uses ``zorder`` to match drag-and-drop reordering.
        """
        from jdaviz.utils import layer_is_image_data
        from glue.core.subset_group import GroupedSubset
        eligible = [
            lyr for lyr in self.viewer.state.layers
            if (lyr.visible and layer_is_image_data(lyr.layer)
                and not isinstance(lyr.layer, GroupedSubset))
        ]
        if not eligible:
            return None
        return max(eligible, key=lambda lyr: lyr.zorder)

    def _build_custom_widgets(self):
        raise NotImplementedError  # pragma: no cover

    def _on_selection_changed(self, new_selected):
        raise NotImplementedError  # pragma: no cover

    def _on_layer_state_change(self, *args):
        """
        Called by the echo framework when the observed layer-state property
        changes externally (e.g. via plot options).  Updates the toolbar widget.

        Any potential feedback loop (this → _selection_callback → layer_state →
        echo again) terminates naturally: the second assignment to
        ``custom_widget_selected`` carries the same value, so traitlets' equality
        check suppresses the observer and no further calls occur.
        """
        toolbar = getattr(self.viewer, 'toolbar', None)
        if toolbar is None or toolbar.tool_override_mode != self._override_title:
            return
        new_widgets = self._build_custom_widgets()
        toolbar.custom_widget_selected = [w.get('selected') for w in new_widgets]

    def _register_layer_observer(self):
        """
        Remove any previous layer-state callback and add one on the current
        top layer.  Called on activate and after every top-layer change.
        """
        prop = self._layer_state_property
        if not prop:
            return
        # Remove observer from the previously observed layer (if any)
        if self._current_observed_layer is not None:
            try:
                self._current_observed_layer.remove_callback(
                    prop, self._on_layer_state_change)
            except Exception:  # nosec
                pass
        layer_state = self._get_top_layer_state()
        self._current_observed_layer = layer_state
        if layer_state is not None:
            try:
                layer_state.add_callback(prop, self._on_layer_state_change)
            except Exception:  # nosec
                pass

    def _unregister_layer_observer(self):
        """Remove the layer-state callback.  Called when the override closes."""
        prop = self._layer_state_property
        if prop and self._current_observed_layer is not None:
            try:
                self._current_observed_layer.remove_callback(
                    prop, self._on_layer_state_change)
            except Exception:  # nosec
                pass
        self._current_observed_layer = None

    def _register_zorder_callbacks(self):
        """Add a zorder callback on every current layer state."""
        for lyr in self.viewer.state.layers:
            try:
                lyr.add_callback('zorder', self._on_zorder_changed)
            except Exception:  # nosec
                pass

    def _unregister_zorder_callbacks(self):
        """Remove the zorder callback from every current layer state."""
        for lyr in self.viewer.state.layers:
            try:
                lyr.remove_callback('zorder', self._on_zorder_changed)
            except Exception:  # nosec
                pass

    def _on_zorder_changed(self, *args):
        """Called when any layer's zorder changes (drag-and-drop in data menu)."""
        self._on_top_layer_changed()

    def _on_top_layer_changed(self, *args):
        """
        Called when the layers list changes or any layer's zorder changes.
        Re-registers all observers so the widget always tracks the current top layer.
        """
        toolbar = getattr(self.viewer, 'toolbar', None)
        if toolbar is None or toolbar.tool_override_mode != self._override_title:
            return
        # Refresh zorder callbacks in case layers were added/removed
        self._unregister_zorder_callbacks()
        self._register_zorder_callbacks()
        # Re-register the main property observer on the new top layer
        self._register_layer_observer()
        # Update the widget to reflect the new top layer's current value
        new_widgets = self._build_custom_widgets()
        toolbar.custom_widget_selected = [w.get('selected') for w in new_widgets]

    def activate(self):
        custom_widgets = self._build_custom_widgets()
        self.viewer.toolbar.override_tools(
            [],                              # no extra tool buttons – just close
            self._override_title,
            custom_widgets=custom_widgets,
            custom_widgets_callback=self._build_custom_widgets,
            selection_callback=self._on_selection_changed,
        )
        # Register echo callback on the current top layer so external changes
        # (e.g. from plot options or API) update the widget in real time.
        self._register_layer_observer()
        # Register zorder callbacks including drag-and-drop reordering.
        self._register_zorder_callbacks()
        # Also watch the viewer's layer list so that data add/remove is caught.
        if hasattr(self.viewer, 'state'):
            try:
                self.viewer.state.add_callback('layers', self._on_top_layer_changed)
            except Exception:  # nosec
                pass

        # Combined cleanup: remove all registered callbacks.
        def _cleanup():
            self._unregister_layer_observer()
            self._unregister_zorder_callbacks()
            if hasattr(self.viewer, 'state'):
                try:
                    self.viewer.state.remove_callback('layers', self._on_top_layer_changed)
                except Exception:  # nosec
                    pass

        self.viewer.toolbar._pre_clear_callback = _cleanup
        # _post_refresh_callback re-registers the echo observer after any
        # _refresh_custom_widgets call (e.g. triggered by hub messages).
        self.viewer.toolbar._post_refresh_callback = self._register_layer_observer


@viewer_tool
class ImageColormapTool(_BaseTopImageLyrLool):
    """Select the colormap for the top visible image layer."""
    # placeholder icon – replace with a dedicated colormap icon later
    icon = os.path.join(ICON_DIR, 'colormap.svg')
    tool_id = 'jdaviz:image_colormap'
    action_text = 'Select colormap'
    tool_tip = 'Select the colormap for the top visible image layer'
    _tool_tip_template = 'Select the colormap for {layer_ref}'
    _override_title = 'Colormap'
    _layer_state_property = 'cmap'

    def _build_custom_widgets(self):
        from jdaviz.utils import glue_colormaps
        items = [{'label': name, 'value': name} for name, _ in glue_colormaps.members]
        # Determine the current colormap name for the top layer
        current = glue_colormaps.members[0][0]
        layer_state = self._get_top_layer_state()
        if layer_state is not None and layer_state.cmap is not None:
            try:
                current = glue_colormaps.name_from_cmap(layer_state.cmap)
            except ValueError:
                pass
        return [{'type': 'select', 'label': 'Colormap', 'items': items,
                 'selected': current, 'multiselect': False, 'sync_to_state': True}]

    def _on_selection_changed(self, new_selected):
        if not new_selected:
            return
        from jdaviz.utils import glue_colormaps
        cmap_name = new_selected[0]
        try:
            cmap = glue_colormaps[cmap_name]
        except KeyError:
            return
        layer_state = self._get_top_layer_state()
        if layer_state is not None:
            layer_state.cmap = cmap


@viewer_tool
class ImageStretchTool(_BaseTopImageLyrLool):
    """Select the stretch function for the top visible image layer."""
    icon = os.path.join(ICON_DIR, 'stretch_bounds.svg')
    tool_id = 'jdaviz:image_stretch'
    action_text = 'Select stretch'
    tool_tip = 'Select the stretch function for the top visible image layer'
    _tool_tip_template = 'Select the stretch function for {layer_ref}'
    _override_title = 'Stretch'
    _layer_state_property = 'stretch'

    # Per-stretch icons; keys are glue stretch IDs.  Stretches with no entry
    # fall back to the generic stretch_bounds icon set as ``icon``.
    _stretch_icon_paths = {
        'linear': os.path.join(ICON_DIR, 'lin.svg'),
        'log': os.path.join(ICON_DIR, 'log.svg'),
        'arcsinh': os.path.join(ICON_DIR, 'asinh.svg'),
        'spline': os.path.join(ICON_DIR, 'spln.svg'),
        'sqrt': os.path.join(ICON_DIR, 'sqrt.svg'),
        'DQ': os.path.join(ICON_DIR, 'dq.svg'),
    }
    # Tracks which layer the always-on stretch observer is registered on
    # (separate from _current_observed_layer which is only active during override).
    _icon_observed_layer = None

    def __init__(self, viewer):
        super().__init__(viewer)
        # Pre-load all stretch-specific icon data URIs.
        self._stretch_imgs = {}
        for key, path in self._stretch_icon_paths.items():
            try:
                self._stretch_imgs[key] = read_icon(path, 'svg+xml')
            except Exception:  # nosec
                pass
        self._default_img = read_icon(self.icon, 'svg+xml')

        # Register an always-on echo callback on the current top layer's
        # stretch so the icon updates even when the override is not active.
        self._register_icon_stretch_observer()

        # Watch for layer-list changes so we re-register on the new top layer.
        if hasattr(viewer, 'state'):
            try:
                viewer.state.add_callback('layers', self._refresh_icon_state)
            except Exception:  # nosec
                pass

    # ------------------------------------------------------------------
    # Dynamic icon helpers
    # ------------------------------------------------------------------

    def _get_img_for_stretch(self, stretch_key):
        """Return the pre-loaded icon data URI for *stretch_key*."""
        return self._stretch_imgs.get(stretch_key, self._default_img)

    def get_img(self):
        """Hook called by ``NestedJupyterToolbar._update_tool_visibilities``.

        Returns the icon that reflects the current top layer's stretch, or
        *None* to keep the existing icon.
        """
        layer_state = self._get_top_layer_state()
        if layer_state is None or not hasattr(layer_state, 'stretch'):
            return None
        try:
            return self._get_img_for_stretch(layer_state.stretch)
        except Exception:  # nosec
            return None

    def _update_toolbar_icon(self):
        """Push the current stretch icon into ``tools_data`` so the Vue toolbar updates."""
        toolbar = getattr(self.viewer, 'toolbar', None)
        if toolbar is None or self.tool_id not in getattr(toolbar, 'tools_data', {}):
            return
        img = self.get_img()
        if img is None:
            return
        toolbar.tools_data = {
            **toolbar.tools_data,
            self.tool_id: {**toolbar.tools_data[self.tool_id], 'img': img},
        }

    def _register_icon_stretch_observer(self):
        """Register (or re-register) an always-on echo callback on the current
        top layer's *stretch* property."""
        if self._icon_observed_layer is not None:
            try:
                self._icon_observed_layer.remove_callback(
                    'stretch', self._on_icon_stretch_changed)
            except Exception:  # nosec
                pass
        layer_state = self._get_top_layer_state()
        self._icon_observed_layer = layer_state
        if layer_state is not None and hasattr(layer_state, 'stretch'):
            try:
                layer_state.add_callback('stretch', self._on_icon_stretch_changed)
            except Exception:  # nosec
                pass

    def _on_icon_stretch_changed(self, *args):
        """Echo callback: top layer's stretch changed → update the toolbar icon."""
        self._update_toolbar_icon()

    def _refresh_icon_state(self, *args):
        """Called when ``viewer.state.layers`` changes: re-registers the stretch
        observer on the new top layer and refreshes the icon."""
        self._register_icon_stretch_observer()
        self._update_toolbar_icon()

    def _build_custom_widgets(self):
        from glue.config import stretches as glue_stretches
        items = [
            {'label': glue_stretches.display_func(key), 'value': key}
            for key in glue_stretches.members
        ]
        # Determine the current stretch for the top layer
        keys = list(glue_stretches.members.keys())
        current = keys[0] if keys else 'linear'
        layer_state = self._get_top_layer_state()
        if layer_state is not None and hasattr(layer_state, 'stretch'):
            try:
                current = layer_state.stretch
            except Exception:  # nosec
                pass
        return [{'type': 'select', 'label': 'Stretch', 'items': items,
                 'selected': current, 'multiselect': False, 'sync_to_state': True}]

    def _on_selection_changed(self, new_selected):
        if not new_selected:
            return
        stretch_key = new_selected[0]
        layer_state = self._get_top_layer_state()
        if layer_state is not None and hasattr(layer_state, 'stretch'):
            try:
                layer_state.stretch = stretch_key
            except Exception:  # nosec
                pass


@viewer_tool
class ImageOpacityTool(_BaseTopImageLyrLool):
    """Set the opacity of the top visible image layer via a slider."""
    # placeholder icon – replace with a dedicated opacity icon later
    icon = os.path.join(ICON_DIR, 'opacity.svg')
    tool_id = 'jdaviz:image_opacity'
    action_text = 'Set opacity'
    tool_tip = 'Adjust the opacity of the top visible image layer'
    _tool_tip_template = 'Adjust the opacity of {layer_ref}'
    _override_title = 'Opacity'
    _layer_state_property = 'alpha'

    def _build_custom_widgets(self):
        layer_state = self._get_top_layer_state()
        current = 1.0
        if layer_state is not None and hasattr(layer_state, 'alpha'):
            try:
                current = float(layer_state.alpha)
            except Exception:  # nosec
                pass
        return [{'type': 'slider',
                 'min': 0.0, 'max': 1.0, 'step': 0.02,
                 'selected': current}]

    def _on_selection_changed(self, new_selected):
        if not new_selected:
            return
        layer_state = self._get_top_layer_state()
        if layer_state is not None:
            try:
                layer_state.alpha = float(new_selected[0])
            except Exception:  # nosec
                pass
