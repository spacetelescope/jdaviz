import time
import os

import astropy.units as u
from echo import delay_callback
from glue.config import viewer_tool
from glue.viewers.common.tool import CheckableTool
import numpy as np
from specutils import Spectrum

from jdaviz.core.events import SliceToolStateMessage, SliceSelectSliceMessage
from jdaviz.core.tools import PanZoom, BoxZoom, _MatchedZoomMixin
from jdaviz.configs.default.plugins.tools import ProfileFromCube
from jdaviz.configs.cubeviz.plugins.viewers import CubevizImageView
from jdaviz.utils import get_spatial_wcs

__all__ = []

ICON_DIR = os.path.join(os.path.dirname(__file__), '..', '..', '..', 'data', 'icons')


def _get_viewer_spatial_wcs(viewer):
    """Celestial WCS of the reference data of ``viewer``, or `None` if not available."""
    return get_spatial_wcs(getattr(viewer.state.reference_data, 'coords', None))


def _pixel_scale_at(wcs, x, y):
    """Mean angular size of a pixel of the celestial ``wcs`` at pixel position (x, y)."""
    center, right, up = (wcs.pixel_to_world(x + dx, y + dy)
                         for dx, dy in ((0, 0), (1, 0), (0, 1)))
    return np.sqrt(center.separation(right) * center.separation(up)).to(u.deg)


def _get_sky_center_radius(viewer):
    """Sky coordinate of the center of ``viewer`` and the angular distance from there to
    its nearest edge, or `None` if they cannot be determined."""
    wcs = _get_viewer_spatial_wcs(viewer)
    state = viewer.state
    limits = (state.x_min, state.x_max, state.y_min, state.y_max)
    if wcs is None or None in limits or not np.all(np.isfinite(limits)):
        return None

    x_cen = 0.5 * (state.x_min + state.x_max)
    y_cen = 0.5 * (state.y_min + state.y_max)
    radius_pix = 0.5 * min(abs(state.x_max - state.x_min), abs(state.y_max - state.y_min))
    return wcs.pixel_to_world(x_cen, y_cen), radius_pix * _pixel_scale_at(wcs, x_cen, y_cen)


def _set_sky_center_radius(viewer, sky_center, sky_radius):
    """Set the limits of ``viewer`` to the given center and radius on the sky, using the
    orientation of its own reference data."""
    wcs = _get_viewer_spatial_wcs(viewer)
    if wcs is None:
        return

    x_cen, y_cen = wcs.world_to_pixel(sky_center)
    radius_pix = (sky_radius / _pixel_scale_at(wcs, x_cen, y_cen)).to_value(
        u.dimensionless_unscaled)
    if not np.all(np.isfinite((x_cen, y_cen, radius_pix))) or radius_pix <= 0:
        return

    state = viewer.state
    with delay_callback(state, 'x_min', 'x_max', 'y_min', 'y_max'):
        state.x_min, state.x_max = float(x_cen - radius_pix), float(x_cen + radius_pix)
        state.y_min, state.y_max = float(y_cen - radius_pix), float(y_cen + radius_pix)
        # expand the longer axis to match the shape of this viewer
        state._adjust_limits_aspect()


class _PixelMatchedZoomMixin(_MatchedZoomMixin):
    match_axes = []
    disable_matched_zoom_in_other_viewer = True

    @property
    def match_keys(self):
        return ['zoom_center_x', 'zoom_center_y', 'zoom_radius']

    def _is_matched_viewer(self, viewer):
        return isinstance(viewer, CubevizImageView)

    def on_limits_change(self, *args):
        if not getattr(self.viewer.state, 'linked_by_wcs', False):
            # aligned by pixels: the pixel zoom center/radius can be copied directly
            super().on_limits_change(*args)
            return

        # When aligned by WCS, zoom_center_x/y and zoom_radius are in degrees and do not
        # round-trip to the same limits, and each viewer can use a different orientation
        # layer as reference data. Match the center and radius on the sky instead.
        sky_region = _get_sky_center_radius(self.viewer)
        if sky_region is None:
            return
        for viewer in self._iter_matched_viewers(include_self=False):
            if getattr(viewer.state, 'linked_by_wcs', False):
                _set_sky_center_radius(viewer, *sky_region)


@viewer_tool
class PixelMatchPanZoom(_PixelMatchedZoomMixin, PanZoom):
    """Like MatchPanZoom in Imviz but for cube viewers, matching by pixels or,
    when aligned by WCS, by the center and radius on the sky.
    """
    icon = os.path.join(ICON_DIR, 'panzoom_match.svg')
    tool_id = 'jdaviz:pixelpanzoommatch'
    action_text = 'Pan, matching between viewers'
    tool_tip = 'Pan (click-drag) and zoom (scroll) in this viewer to see the same regions in other viewers'  # noqa


@viewer_tool
class PixelMatchBoxZoom(_PixelMatchedZoomMixin, BoxZoom):
    """Like MatchBoxZoom in Imviz but for cube viewers, matching by pixels or,
    when aligned by WCS, by the center and radius on the sky.
    """
    icon = os.path.join(ICON_DIR, 'zoom_box_match.svg')
    tool_id = 'jdaviz:pixelboxzoommatch'
    action_text = 'Box zoom, matching between viewers'
    tool_tip = 'Zoom to a drawn rectangle in all viewers'


@viewer_tool
class SelectSlice(CheckableTool):
    icon = os.path.join(ICON_DIR, 'slice.svg')
    tool_id = 'jdaviz:selectslice'
    action_text = 'Select cube slice'
    tool_tip = 'Select cube slice'
    keep_visible_in_focus_mode = True

    def __init__(self, viewer, **kwargs):
        self._time_last = 0
        super().__init__(viewer, **kwargs)

    def is_visible(self):
        # visible if any cube-like data is present
        for dc in self.viewer.jdaviz_app.data_collection:
            if dc.ndim == 3:
                return True
        return False

    def activate(self):
        self.viewer.add_event_callback(self.on_mouse_event,
                                       events=['dragmove', 'click'])
        msg = SliceToolStateMessage({'active': True}, viewer=self.viewer, sender=self)
        self.viewer.session.hub.broadcast(msg)

    def deactivate(self):
        self.viewer.remove_event_callback(self.on_mouse_event)
        msg = SliceToolStateMessage({'active': False}, viewer=self.viewer, sender=self)
        self.viewer.session.hub.broadcast(msg)

    def on_mouse_event(self, data):
        if (time.time() - self._time_last) <= 0.2:
            # throttle to 200ms
            return

        msg = SliceSelectSliceMessage(value=data['domain']['x'], sender=self)
        self.viewer.session.hub.broadcast(msg)

        self._time_last = time.time()


@viewer_tool
class SpectrumPerSpaxel(ProfileFromCube):

    icon = os.path.join(ICON_DIR, 'pixelspectra.svg')
    tool_id = 'jdaviz:spectrumperspaxel'
    action_text = 'See spectrum at a single spaxel'
    tool_tip = 'Click on the viewer and see the spectrum at that spaxel in the spectrum viewer'

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._is_moving = False

    def activate(self):
        super().activate()
        for k in ("y_min", "y_max"):
            self._profile_viewer.state.add_callback(k, self.on_limits_change)

    def deactivate(self):
        for k in ("y_min", "y_max"):
            self._profile_viewer.state.remove_callback(k, self.on_limits_change)
        super().deactivate()

    def on_limits_change(self, *args):
        if not self._is_moving:
            self._previous_bounds = self._profile_viewer.get_limits()

    def on_mouse_move(self, data):
        if data['event'] == 'mouseleave':
            self._mark.visible = False
            self._reset_profile_viewer_bounds()
            self._is_moving = False
            return

        self._is_moving = True
        try:
            x = int(np.round(data['domain']['x']))
            y = int(np.round(data['domain']['y']))
            self._mouse_move_worker(x, y)
        finally:
            self._is_moving = False

    def _mouse_move_worker(self, x, y):
        # Use the selected layer from coords_info as long as it's 3D
        coords_dataset = self.viewer.session.application._tools['g-coords-info'].dataset.selected
        if coords_dataset == 'auto':
            cube_data = self.viewer.active_image_layer.layer
        elif coords_dataset == 'none':
            if len(self.viewer.layers):
                cube_data = self.viewer.layers[0].layer
            else:
                return
        else:
            cube_data = self.viewer.session.application._tools['g-coords-info'].dataset.selected_obj

        data_shape = cube_data.ndim if hasattr(cube_data, "ndim") else len(cube_data.shape)
        if data_shape != 3:
            cube_data = [layer.layer for layer in self.viewer.layers if layer.state.visible
                         and layer.layer.ndim == 3]
            if len(cube_data) == 0:
                return
            cube_data = cube_data[0]

        scale = cube_data.meta.get('PIXAR_SR', 1)

        if isinstance(cube_data, Spectrum):
            spectrum = cube_data
        else:
            spectrum = cube_data.get_object(statistic=None)
        # Note: change this when Spectrum.with_spectral_axis is fixed.
        x_unit = self._profile_viewer.state.x_display_unit
        y_unit = self._profile_viewer.state.y_display_unit
        if spectrum.spectral_axis.unit != x_unit:
            new_spectral_axis = spectrum.spectral_axis.to(x_unit)
            spectrum = Spectrum(spectrum.flux, new_spectral_axis)

        if spectrum.spectral_axis_index in [2, -1]:
            x_ind = 0
        else:
            x_ind = 2

        if x >= spectrum.flux.shape[x_ind] or x < 0 or y >= spectrum.flux.shape[1] or y < 0:
            self._reset_profile_viewer_bounds()
            self._mark.visible = False
        else:
            if spectrum.spectral_axis_index in [2, -1]:
                y_values = spectrum.flux[x, y, :].value
            else:
                y_values = spectrum.flux[:, y, x].value
            # Convert to flux if possible and necessary
            if (spectrum.flux.unit.physical_type == 'surface brightness' and
                    'flux' in str(u.Unit(y_unit).physical_type)):
                y_values *= scale
            if np.all(np.isnan(y_values)):
                self._mark.visible = False
                return
            self._mark.update_xy(spectrum.spectral_axis.value, y_values)
            self._mark.visible = True

            # Data might have inf too.
            new_ymin = np.nanmin(y_values)
            new_ymax = np.nanmax(y_values)
            if np.all(np.isfinite([new_ymin, new_ymax])):
                self._profile_viewer.set_limits(y_min=new_ymin * 0.8,
                                                y_max=new_ymax * 1.2)