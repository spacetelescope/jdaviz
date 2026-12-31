import pytest
from astropy import units as u
from astropy.coordinates import SkyCoord
from astropy.table import Table
from astropy.tests.helper import assert_quantity_allclose
from glue.core.link_helpers import LinkSame
from numpy.testing import assert_allclose
from regions import EllipseSkyRegion, RectangleSkyRegion
from astropy.nddata import NDData
from astropy.wcs import WCS
import numpy as np

import jdaviz as jd
from jdaviz.configs.imviz.tests.utils import BaseDeconfiggedImage_WCS_WCS


class TestDefaultOrientation(BaseDeconfiggedImage_WCS_WCS):
    def test_affine_reset_and_linktype(self):
        plg = self.orientation_plugin

        plg.align_by = 'WCS'
        plg.wcs_fast_approximation = False

        # Check that WCS linking is in effect (links should be WCSLink, not LinkSame)
        for link in self.helper._app.data_collection.external_links:
            assert not isinstance(link, LinkSame)

        # wcs_fast_approximation should revert/default to True when change back to Pixels.
        plg.align_by = 'Pixels'
        assert plg.wcs_fast_approximation is True

        # Check that pixel linking is in effect (links should be LinkSame)
        for link in self.helper._app.data_collection.external_links:
            assert isinstance(link, LinkSame)

    def test_astrowidgets_markers_disable_relinking(self):
        lc_plugin = self.orientation_plugin
        lc_plugin.align_by = 'Pixels'

        # Adding markers should disable changing linking from both UI and API.
        assert lc_plugin._obj.need_clear_astrowidget_markers is False
        tbl = Table({'x': (0, 0), 'y': (0, 1)})
        self.viewer.add_markers(tbl, marker_name='xy_markers')

        assert lc_plugin._obj.need_clear_astrowidget_markers is True
        with pytest.raises(ValueError, match="cannot change linking"):
            lc_plugin.align_by = 'WCS'
        assert lc_plugin.align_by == 'Pixels'

        lc_plugin._obj.vue_reset_astrowidget_markers()

        assert lc_plugin._obj.need_clear_astrowidget_markers is False
        lc_plugin.align_by = 'WCS'

    def test_markers_plugin_recompute_positions_pixels_to_wcs(self):
        lc_plugin = self.orientation_plugin
        lc_plugin.align_by = 'Pixels'

        # Blink to second image, if we have to.
        if self.viewer.top_visible_data_label != "has_wcs_2":
            self.viewer.blink_once()

        label_mouseover = self.helper._coords_info
        mp = self.helper.plugins['Markers']

        with mp.as_active():
            # (1, 0) on second image but same sky coordinates as (0, 0) on first.
            label_mouseover._viewer_mouse_event(
                self.viewer, {'event': 'mousemove', 'domain': {'x': 1, 'y': 0}})
            mp._obj._on_viewer_key_event(self.viewer, {'event': 'keydown', 'key': 'm'})

            # (0, 0) on first image.
            self.viewer.blink_once()
            label_mouseover._viewer_mouse_event(
                self.viewer, {'event': 'mousemove', 'domain': {'x': 0, 'y': 0}})
            mp._obj._on_viewer_key_event(self.viewer, {'event': 'keydown', 'key': 'm'})

            lc_plugin.align_by = 'WCS'

            # Both marks stay the same in sky, so this means X and Y w.r.t. reference
            # same on both entries.
            # FIXME: 0.25 offset introduced by fake WCS layer (remove AssertionError).
            #        https://jira.stsci.edu/browse/JDAT-4256
            with pytest.raises(AssertionError):
                assert_allclose(mp._obj.marks["Image"].x, 0)
            with pytest.raises(AssertionError):
                assert_allclose(mp._obj.marks["Image"].y, 0)

            mp.clear_table()

    def test_markers_plugin_recompute_positions_wcs_to_pixels(self):
        lc_plugin = self.orientation_plugin
        lc_plugin.align_by = 'WCS'

        # Blink to second image, if we have to.
        if self.viewer.top_visible_data_label != "has_wcs_2":
            self.viewer.blink_once()

        label_mouseover = self.helper._coords_info
        mp = self.helper.plugins['Markers']

        with mp.as_active():
            # (0, 0) on second image, but linked by WCS.
            label_mouseover._viewer_mouse_event(
                self.viewer, {'event': 'mousemove', 'domain': {'x': 0, 'y': 0}})
            mp._obj._on_viewer_key_event(self.viewer, {'event': 'keydown', 'key': 'm'})

            # (0, 0) on first image.
            self.viewer.blink_once()
            label_mouseover._viewer_mouse_event(
                self.viewer, {'event': 'mousemove', 'domain': {'x': 0, 'y': 0}})
            mp._obj._on_viewer_key_event(self.viewer, {'event': 'keydown', 'key': 'm'})

            lc_plugin.align_by = 'Pixels'

            # Both marks now get separated, so this means X and Y w.r.t. reference
            # are different on both entries.
            # FIXME: 0.25 offset introduced by fake WCS layer (remove AssertionError).
            #        https://jira.stsci.edu/browse/JDAT-4256
            with pytest.raises(AssertionError):
                assert_allclose(mp._obj.marks["Image"].x, [1, 0])

            assert_allclose(mp._obj.marks["Image"].y, 0, atol=1e-08)

            mp.clear_table()


def test_delete_create_viewer_preserves_wcs_linking():
    """Test that WCS linking is preserved when viewer is deleted and recreated."""
    wcs = WCS(naxis=2)
    wcs.wcs.ctype = ['RA---TAN', 'DEC--TAN']
    wcs.wcs.crval = [337.5, -20.8]
    wcs.wcs.crpix = [5, 5]
    wcs.wcs.cdelt = [0.1, 0.1]

    data = NDData(np.random.random((10, 10)), wcs=wcs)
    jd.load(data, data_label='image1', format='Image')

    orientation = jd.plugins['Orientation']
    orientation.align_by = 'WCS'
    assert orientation.align_by.selected == 'WCS'

    # delete the existing viewer
    jd.gca()._app.vue_destroy_viewer_item('Image')
    assert not jd.viewers

    # add a new viewer with the same data
    vc = jd.new_viewers['Image']
    vc.dataset = 'image1[DATA]'
    vc.viewer_label = 'Image (2)'
    vc()

    # verify linking is preserved
    assert 'Image (2)' in jd.viewers
    assert orientation.align_by.selected == 'WCS'


def test_load_cube_when_aligned_by_wcs(deconfigged_helper,
                                       spectrum1d_cube_fluxunit_jy_per_steradian):
    """Loading a cube into an app already aligned by WCS aligns the new cube viewers
    by WCS too, but to their own (3D) default orientation layer rather than to the
    2D one used by the image viewers."""
    from jdaviz.configs.imviz.plugins.orientation.orientation import (
        base_wcs_layer_label, base_cube_wcs_layer_label)

    helper = deconfigged_helper
    cube = spectrum1d_cube_fluxunit_jy_per_steradian
    image = NDData(np.ones((10, 10)), wcs=cube.wcs.celestial, unit=u.Jy / u.sr)
    helper.load(image, data_label='image', format='Image')
    helper.plugins['Orientation'].align_by = 'WCS'
    assert base_cube_wcs_layer_label not in helper._app.data_collection.labels

    # load cube and make sure correct format was determined automatically
    ldr = helper.loaders['object']
    ldr.object = cube
    ldr.importer.data_label = 'cube'
    assert ldr.format == '3D Spectrum'
    ldr.load()

    image_viewer = helper.viewers['Image']._obj.glue_viewer
    assert image_viewer.state.linked_by_wcs is True
    assert image_viewer.state.reference_data.label == base_wcs_layer_label
    assert image_viewer.state.reference_data.ndim == 2

    for name in ('3D Spectrum', '3D Spectrum (1)'):
        cube_viewer = helper.viewers[name]._obj.glue_viewer
        assert cube_viewer.state.linked_by_wcs is True
        assert cube_viewer.state.reference_data.label == base_cube_wcs_layer_label
        assert cube_viewer.state.reference_data.ndim == 3
        state = cube_viewer.state
        assert np.all(np.isfinite([state.x_min, state.x_max, state.y_min, state.y_max]))
        # the cube still renders through the 3D reference layer
        cube_layer = [lyr for lyr in cube_viewer.layers if not lyr.layer.meta.get('_WCS_ONLY')][0]
        assert cube_layer.state.get_sliced_data().shape == (10, 10)


def test_load_2d_spectrum_when_aligned_by_wcs(
        deconfigged_helper, image_nddata_wcs, mos_spectrum2d):
    """Loading a 2D spectrum after enabling WCS alignment must not link its viewer by WCS."""
    helper = deconfigged_helper
    helper.load(image_nddata_wcs, data_label='image', format='Image')
    helper.plugins['Orientation'].align_by = 'WCS'

    helper.load(mos_spectrum2d, data_label='spectrum2d', format='2D Spectrum')

    image_viewer = helper.viewers['Image']._obj.glue_viewer
    spectrum2d_viewer = helper.viewers['2D Spectrum']._obj.glue_viewer
    assert image_viewer.state.linked_by_wcs is True
    assert spectrum2d_viewer.state.linked_by_wcs is False
    assert spectrum2d_viewer.state.reference_data.ndim == 2
    assert np.all(np.isfinite([spectrum2d_viewer.state.x_min,
                               spectrum2d_viewer.state.x_max,
                               spectrum2d_viewer.state.y_min,
                               spectrum2d_viewer.state.y_max]))


class TestNonDefaultOrientation(BaseDeconfiggedImage_WCS_WCS):
    def test_N_up_multi_viewer(self):
        lc_plugin = self.orientation_plugin
        lc_plugin.align_by = 'WCS'

        # Should automatically be applied as reference to first viewer.
        lc_plugin.set_north_up_east_left()

        # This would set a different reference to second viewer.
        viewer_2 = self.helper.new_viewers['Image']()
        viewer_2.data_menu.add_data("has_wcs_1")
        lc_plugin.viewer = viewer_2._obj.reference

        lc_plugin.set_north_up_east_right()

        assert self.viewer.state.reference_data.label == "North-up, East-left"
        assert viewer_2._obj.glue_viewer.state.reference_data.label == "North-up, East-right"

        # Change orientation in second viewer from UI and ensure plugin selection is the same
        lc_plugin.viewer.selected = "Image"
        self.helper._app._change_reference_data("Default orientation", viewer_2._obj.reference)
        assert lc_plugin.orientation.selected == "North-up, East-left"

        # Both viewers should revert back to same reference when pixel-linked.
        lc_plugin.align_by = 'Pixels'
        assert self.viewer.state.reference_data.label == "has_wcs_1"
        assert viewer_2._obj.glue_viewer.state.reference_data.label == "has_wcs_1"

        lc_plugin.align_by = 'WCS'
        assert self.viewer.state.reference_data.label == "Default orientation"
        assert viewer_2._obj.glue_viewer.state.reference_data.label == "Default orientation"

    def test_custom_orientation(self):
        lc_plugin = self.orientation_plugin
        lc_plugin.align_by = 'WCS'
        lc_plugin.viewer = "Image"

        lc_plugin.rotation_angle = 42  # Triggers auto-label
        lc_plugin.add_orientation(rotation_angle=None, east_left=True, label=None,
                                  set_on_create=True, wrt_data=None)
        assert self.viewer.state.reference_data.label == "CCW 42.00 deg (E-left)"


class TestDeleteOrientation(BaseDeconfiggedImage_WCS_WCS):

    def test_delete_orientation_multi_viewer(self):
        lc_plugin = self.orientation_plugin
        lc_plugin.align_by = 'WCS'

        # Should automatically be applied as reference to first viewer.
        lc_plugin.set_north_up_east_left()

        # This would set a different reference to second viewer.
        viewer_2 = self.helper.new_viewers['Image']()
        viewer_2.data_menu.add_data("has_wcs_1")
        lc_plugin.viewer = viewer_2._obj.reference
        lc_plugin.orientation = "North-up, East-left"

        self.helper._app.data_item_remove("North-up, East-left")

        assert self.viewer.state.reference_data.label == "Default orientation"
        assert viewer_2._obj.glue_viewer.state.reference_data.label == "Default orientation"

    @pytest.mark.parametrize("klass", [EllipseSkyRegion, RectangleSkyRegion])
    @pytest.mark.parametrize(
        ("angle", "sbst_theta"),
        [(0.5 * u.rad, 2.641593),
         (-0.5 * u.rad, 3.641589)])
    def test_delete_orientation_with_subset(self, klass, angle, sbst_theta):
        lc_plugin = self.orientation_plugin
        lc_plugin.align_by = 'WCS'

        # Should automatically be applied as reference to first viewer.
        lc_plugin.set_north_up_east_left()

        # Create rotated shape
        reg = klass(center=SkyCoord(ra=337.51931488, dec=-20.83187472, unit="deg"),
                    width=2.4 * u.arcsec, height=1.2 * u.arcsec, angle=angle)
        self.subset_plugin.import_region(reg)

        # Switch to N-up E-right
        lc_plugin.set_north_up_east_right()

        self.helper._app.data_item_remove("North-up, East-left")

        # Check that E-right still linked to default
        assert len(self.helper._app.data_collection.external_links) == 3
        assert self.helper._app.data_collection.external_links[2].data1.label == "Default orientation"  # noqa: E501
        assert self.helper._app.data_collection.external_links[2].data2.label == "North-up, East-right"  # noqa: E501

        # Check that the subset got reparented and the angle is correct in the display
        subset_group = self.helper._app.data_collection.subset_groups[0]
        nuer_data = self.helper._app.data_collection['North-up, East-right']
        assert subset_group.subset_state.xatt in nuer_data.components
        assert_allclose(subset_group.subset_state.roi.theta, sbst_theta, rtol=1e-5)

        out_reg = self.helper._app.get_subsets(include_sky_region=True)["Subset 1"][0]["sky_region"]
        assert_allclose(out_reg.center.ra.deg, reg.center.ra.deg)
        assert_allclose(out_reg.center.dec.deg, reg.center.dec.deg)

        assert_quantity_allclose(out_reg.width, reg.width, rtol=1e-5)
        assert_quantity_allclose(out_reg.height, reg.height, rtol=1e-5)

        if isinstance(klass, EllipseSkyRegion):
            assert_quantity_allclose(out_reg.angle, reg.angle, rtol=1e-5)

        elif isinstance(klass, RectangleSkyRegion):
            # FIXME: However, sky angle has to stay the same as per regions convention.
            with pytest.raises(AssertionError, match="Not equal to tolerance"):
                assert_quantity_allclose(out_reg.angle, reg.angle)


class TestOrientationNoData(BaseDeconfiggedImage_WCS_WCS):
    def test_create_no_data(self):
        lc_plugin = self.orientation_plugin
        lc_plugin.align_by = 'WCS'

        viewer_2 = self.helper.new_viewers['Image']()
        lc_plugin.viewer = viewer_2._obj.reference

        with pytest.raises(ValueError, match="Viewer must have data loaded"):
            lc_plugin.set_north_up_east_left()

    def test_select_no_data(self):
        lc_plugin = self.orientation_plugin
        lc_plugin.align_by = 'WCS'

        lc_plugin.set_north_up_east_left()

        viewer_2 = self.helper.new_viewers['Image']()
        lc_plugin.viewer = viewer_2._obj.reference
        # This would error prior to bugfix
        lc_plugin.orientation = "North-up, East-left"
        viewer_2.data_menu.add_data("has_wcs_1")
