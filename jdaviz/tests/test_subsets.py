import warnings

import numpy as np
import pytest
import regions
from astropy import units as u
from astropy.tests.helper import assert_quantity_allclose
from astropy.utils.data import get_pkg_data_filename
from glue.core.roi import CircularROI, CircularAnnulusROI, EllipticalROI, RectangularROI, XRangeROI
from glue.core.subset import RangeSubsetState, RoiSubsetState
from packaging.version import Version

from glue.core.exceptions import IncompatibleAttribute
from glue.core.subset_group import GroupedSubset
from regions import (PixCoord, CirclePixelRegion, CircleSkyRegion, RectanglePixelRegion,
                     EllipsePixelRegion, CircleAnnulusPixelRegion)
from numpy.testing import assert_allclose
from specutils import SpectralRegion, Spectrum
from astropy.nddata import NDData
from astropy.utils.data import download_file

from jdaviz.utils import get_subset_type, MultiMaskSubsetState


# due to improvements in calculations in the regions package, different versions
# result in different values for the center of a region. Remove these when we min
# pin regions to specific version that is hopefully more stable.
_reg_ver = Version(regions.__version__)
IS_REGIONS_0_11_OR_OLDER = _reg_ver <= Version('0.11')
IS_BETWEEN_REGIONS_0_11_0_12 = Version('0.11') < _reg_ver <= Version('0.12')
IS_REGIONS_NEWER_THAN_0_12 = Version('0.12') < _reg_ver


def test_mixed_subset_classification():
    spatial_state = RoiSubsetState(roi=CircularROI(xc=0, yc=0, radius=1))
    spectral_state = RangeSubsetState(1, 2)

    assert get_subset_type(spatial_state) == 'spatial'
    assert get_subset_type(spectral_state) == 'temporal'
    assert get_subset_type(spatial_state | spectral_state) == 'mixed'


@pytest.mark.parametrize('align_by', ['Pixels', 'WCS'])
def test_image_subset_with_cube(deconfigged_helper,
                                spectrum1d_cube_fluxunit_jy_per_steradian, align_by):
    helper = deconfigged_helper
    cube = spectrum1d_cube_fluxunit_jy_per_steradian
    helper.load(cube, data_label='cube')
    image = NDData(np.ones((10, 10)), wcs=cube.wcs.celestial, unit=u.Jy / u.sr)
    helper.load(image, data_label='image', format='Image')
    helper.plugins['Orientation'].align_by = align_by

    image_viewer = helper.viewers['Image']._obj.glue_viewer
    cube_viewer = helper.viewers['3D Spectrum']._obj.glue_viewer
    image_viewer.apply_roi(CircularROI(xc=4, yc=4, radius=2))

    subsets = helper._app.data_collection.subset_groups
    assert len(subsets) == 1
    assert subsets[0].subset_state.xatt.parent is image_viewer.state.reference_data
    region = helper.plugins['Subset Tools'].get_regions()['Subset 1']
    assert isinstance(region, CircleSkyRegion if align_by == 'WCS' else CirclePixelRegion)

    assert any(layer.layer.label == 'Subset 1' for layer in image_viewer.layers)
    assert all(layer.layer.label != 'Subset 1' for layer in cube_viewer.layers)
    assert 'Subset 1' not in cube_viewer.data_menu.layer.choices

    aperture = helper.plugins['Aperture Photometry']._obj.aperture
    aperture.selected = 'Subset 1'
    x, y, validity = aperture._get_mark_coords_and_validate(image_viewer)
    assert validity['is_aperture']
    assert len(x) == len(y) > 1
    assert np.any(np.isfinite(x) & np.isfinite(y))
    x, y, validity = aperture._get_mark_coords_and_validate(cube_viewer)
    assert not validity['is_aperture']
    assert len(x) == len(y) == 0

    extraction = helper.plugins['3D Spectral Extraction']
    assert 'Subset 1' not in extraction.aperture.choices
    assert 'Subset 1' not in extraction.background.choices

    # Composite subsets must remain excluded, including when cube data is re-added.
    state = subsets[0].subset_state
    subsets[0].subset_state = state | state.copy()
    helper._app.remove_data_from_viewer(cube_viewer.reference, 'cube')
    helper._app.add_data_to_viewer(cube_viewer.reference, 'cube')
    assert any(layer.layer.label == 'Subset 1' for layer in image_viewer.layers)
    assert all(layer.layer.label != 'Subset 1' for layer in cube_viewer.layers)
    assert 'Subset 1' not in cube_viewer.data_menu.layer.choices
    assert 'Subset 1' not in extraction.aperture.choices
    assert 'Subset 1' not in extraction.background.choices


@pytest.mark.parametrize('align_by', ['Pixels', 'WCS'])
@pytest.mark.parametrize('draw_in', ['3D Spectrum', '3D Spectrum (1)'])
def test_cube_subset_with_image_extraction(deconfigged_helper,
                                           spectrum1d_cube_fluxunit_jy_per_steradian,
                                           align_by, draw_in):
    # Subsets drawn on either the flux or uncertainty cube viewer must remain
    # usable for spectral extraction when an image is also loaded, including
    # when aligned by WCS (relinking must not disconnect the cubes).
    helper = deconfigged_helper
    cube = spectrum1d_cube_fluxunit_jy_per_steradian
    helper.load(cube, data_label='cube')
    image = NDData(np.ones((10, 10)), wcs=cube.wcs.celestial, unit=u.Jy / u.sr)
    helper.load(image, data_label='image', format='Image')
    helper.plugins['Orientation'].align_by = align_by

    viewer = helper.viewers[draw_in]._obj.glue_viewer
    viewer.apply_roi(CircularROI(xc=1.5, yc=2, radius=1.5))

    # the subset mask must be computable on both the flux and uncertainty
    # cubes, so that the subset is drawable in both cube viewers and
    # extraction can propagate uncertainties
    dc = helper._app.data_collection
    subset_state = dc.subset_groups[0].subset_state
    for label in ('cube', 'cube [UNC]'):
        assert dc[label].get_mask(subset_state=subset_state).sum() > 0

    for name in ('3D Spectrum', '3D Spectrum (1)'):
        cube_viewer = helper.viewers[name]._obj.glue_viewer
        assert any(layer.layer.label == 'Subset 1' for layer in cube_viewer.layers)
        assert 'Subset 1' in cube_viewer.data_menu.layer.choices

    extraction = helper.plugins['3D Spectral Extraction']
    assert 'Subset 1' in extraction.aperture.choices
    # the subset creation triggered a successful automatic extraction
    assert any('Subset 1, sum' in d.label for d in dc)

    extraction.aperture = 'Subset 1'
    assert extraction._obj.aperture_selected_validity['is_aperture']
    spectrum = extraction.extract()
    assert spectrum.flux.ndim == 1
    assert np.any(np.isfinite(spectrum.flux))
    assert spectrum.uncertainty is not None


def test_region_from_subset_2d(cubeviz_helper):
    cubeviz_helper.load_data(np.ones((128, 128, 1)), data_label='Test 2D Flux')

    subset_plugin = cubeviz_helper.plugins['Subset Tools']

    subset_plugin.import_region(
        EllipsePixelRegion(center=PixCoord(x=1, y=3.5), width=2.4, height=6.6))
    subset_plugin.subset.selected = 'Subset 1'

    subsets = cubeviz_helper._app.get_subsets()
    reg = subsets.get('Subset 1')[0]['region']

    assert len(subsets) == 1
    assert isinstance(reg, EllipsePixelRegion)

    assert_allclose(reg.center.x, 1)
    assert_allclose(reg.center.y, 3.5)
    assert_allclose(reg.width, 2.4)
    assert_allclose(reg.height, 6.6)
    assert_allclose(reg.angle.value, 0)

    assert subset_plugin.subset == "Subset 1"
    assert subset_plugin._obj.subset_types == ["EllipticalROI"]
    assert subset_plugin._obj.is_centerable
    for key in ("orig", "value"):
        assert subset_plugin._obj._get_value_from_subset_definition(
            0, "X Center", key) == 1
        assert subset_plugin._obj._get_value_from_subset_definition(
            0, "Y Center", key) == 3.5
        assert subset_plugin._obj._get_value_from_subset_definition(
            0, "X Radius", key) == 1.2
        assert subset_plugin._obj._get_value_from_subset_definition(
            0, "Y Radius", key) == 3.3
        assert subset_plugin._obj._get_value_from_subset_definition(0, "Angle", key) == 0

    # Recenter GUI should not be exposed, but API call would raise exception.
    with pytest.raises(NotImplementedError, match='Cannot recenter'):
        subset_plugin.recenter()


def test_region_from_subset_3d(cubeviz_helper):
    cubeviz_helper.load_data(np.ones((128, 128, 256)), data_label='Test 3D Flux')

    subset_plugin = cubeviz_helper.plugins['Subset Tools']
    assert subset_plugin._obj.subset_selected == "Create New"

    subset_plugin.import_region(RectangularROI(1, 3.5, -0.2, 3.3))
    subset_plugin.subset.selected = 'Subset 1'

    subsets = cubeviz_helper._app.get_subsets()
    reg = cubeviz_helper._app.get_subsets('Subset 1', object_only=True)[0]

    assert len(subsets) == 1
    assert isinstance(reg, RectanglePixelRegion)

    assert_allclose(reg.center.x, 2.25)
    assert_allclose(reg.center.y, 1.55)
    assert_allclose(reg.width, 2.5)
    assert_allclose(reg.height, 3.5)
    assert_allclose(reg.angle.value, 0)

    assert subset_plugin._obj.subset_selected == "Subset 1"
    assert subset_plugin._obj.subset_types == ["RectangularROI"]
    assert subset_plugin._obj.is_centerable
    assert subset_plugin.get_center() == (2.25, 1.55)
    for key in ("orig", "value"):
        assert subset_plugin._obj._get_value_from_subset_definition(0, "Xmin", key) == 1
        assert subset_plugin._obj._get_value_from_subset_definition(0, "Xmax", key) == 3.5
        assert subset_plugin._obj._get_value_from_subset_definition(0, "Ymin", key) == -0.2
        assert subset_plugin._obj._get_value_from_subset_definition(0, "Ymax", key) == 3.3
        assert subset_plugin._obj._get_value_from_subset_definition(0, "Angle", key) == 0

    # Mimic user changing something in Subset GUI.
    subset_plugin._obj._set_value_in_subset_definition(0, "Xmin", "value", 2)
    subset_plugin._obj._set_value_in_subset_definition(0, "Ymin", "value", 0)
    subset_plugin._obj._set_value_in_subset_definition(0, "Angle", "value", 45)  # ccw deg
    # "orig" is unchanged until user clicks Update button.
    assert subset_plugin._obj._get_value_from_subset_definition(0, "Xmin", "orig") == 1
    assert subset_plugin._obj._get_value_from_subset_definition(0, "Ymin", "orig") == -0.2
    assert subset_plugin._obj._get_value_from_subset_definition(0, "Angle", "orig") == 0
    subset_plugin._obj.vue_update_subset()
    for key in ("orig", "value"):
        assert subset_plugin._obj._get_value_from_subset_definition(0, "Xmin", key) == 2
        assert subset_plugin._obj._get_value_from_subset_definition(0, "Xmax", key) == 3.5
        assert subset_plugin._obj._get_value_from_subset_definition(0, "Ymin", key) == 0
        assert subset_plugin._obj._get_value_from_subset_definition(0, "Ymax", key) == 3.3
        assert subset_plugin._obj._get_value_from_subset_definition(0, "Angle", key) == 45

    subsets = cubeviz_helper._app.get_subsets()
    reg = subsets.get('Subset 1')[0]['region']

    assert_allclose(reg.center.x, 2.75)
    assert_allclose(reg.center.y, 1.65)
    assert_allclose(reg.width, 1.5)
    assert_allclose(reg.height, 3.3)
    assert_allclose(reg.angle.to_value(u.deg), 45)  # Might be stored in radians

    # Move the rectangle
    subset_plugin.set_center((3, 2), update=True)
    subsets = cubeviz_helper._app.get_subsets()
    reg = subsets.get('Subset 1')[0]['region']
    assert_allclose(reg.center.x, 3)
    assert_allclose(reg.center.y, 2)
    assert_allclose(reg.width, 1.5)
    assert_allclose(reg.height, 3.3)
    assert_allclose(reg.angle.to_value(u.deg), 45)  # Might be stored in radians

    # Circular Subset
    subset_plugin.import_region(CircularROI(xc=3, yc=4, radius=2.4))
    subset_plugin.subset.selected = 'Subset 2'

    assert subset_plugin._obj.subset_selected == "Subset 2"
    assert subset_plugin._obj.subset_types == ["CircularROI"]
    assert subset_plugin._obj.is_centerable
    for key in ("orig", "value"):
        assert subset_plugin._obj._get_value_from_subset_definition(
            0, "X Center", key) == 3
        assert subset_plugin._obj._get_value_from_subset_definition(
            0, "Y Center", key) == 4
        assert subset_plugin._obj._get_value_from_subset_definition(
            0, "Radius", key) == 2.4

    # Circular Annulus Subset
    subset_plugin.import_region(CircularAnnulusROI(xc=5, yc=6, inner_radius=2, outer_radius=4))
    subset_plugin.subset.selected = 'Subset 3'

    assert subset_plugin._obj.subset_selected == "Subset 3"
    assert subset_plugin._obj.subset_types == ["CircularAnnulusROI"]
    for key in ("orig", "value"):
        assert subset_plugin._obj._get_value_from_subset_definition(
            0, "X Center", key) == 5
        assert subset_plugin._obj._get_value_from_subset_definition(
            0, "Y Center", key) == 6
        assert subset_plugin._obj._get_value_from_subset_definition(
            0, "Inner Radius", key) == 2
        assert subset_plugin._obj._get_value_from_subset_definition(
            0, "Outer Radius", key) == 4


def test_region_from_subset_profile(cubeviz_helper, spectral_cube_wcs):
    data = Spectrum(flux=np.ones((128, 128, 256)) * u.nJy, wcs=spectral_cube_wcs)
    subset_plugin = cubeviz_helper.plugins['Subset Tools']._obj

    cubeviz_helper.load_data(data, data_label='Test 1D Flux')

    spectral_axis_unit = u.Unit(cubeviz_helper.plugins['Unit Conversion'].spectral_unit.selected)
    subset_plugin.import_region(SpectralRegion(5*spectral_axis_unit, 15.5*spectral_axis_unit))
    subset_plugin.subset.selected = 'Subset 1'

    subsets = cubeviz_helper._app.get_subsets(spectral_only=True)
    reg = subsets.get('Subset 1')

    assert len(subsets) == 1
    assert isinstance(reg, SpectralRegion)
    assert_quantity_allclose(reg.lower, 5.0 * u.Hz)
    assert_quantity_allclose(reg.upper, 15.5 * u.Hz)

    assert subset_plugin.subset_selected == "Subset 1"
    assert subset_plugin.subset_types == ["Range"]
    assert subset_plugin.is_centerable
    assert_allclose(subset_plugin.get_center(), 10.25)
    for key in ("orig", "value"):
        assert subset_plugin._get_value_from_subset_definition(0, "Lower bound", key) == 5
        assert subset_plugin._get_value_from_subset_definition(0, "Upper bound", key) == 15.5

    # Mimic user changing something in Subset GUI.
    subset_plugin._set_value_in_subset_definition(0, "Lower bound", "value", 10)
    # "orig" is unchanged until user clicks Update button.
    assert subset_plugin._get_value_from_subset_definition(0, "Lower bound", "orig") == 5
    subset_plugin.vue_update_subset()
    for key in ("orig", "value"):
        assert subset_plugin._get_value_from_subset_definition(0, "Lower bound", key) == 10
        assert subset_plugin._get_value_from_subset_definition(0, "Upper bound", key) == 15.5

    subsets = cubeviz_helper._app.get_subsets(spectral_only=True)
    reg = subsets.get('Subset 1')

    assert_quantity_allclose(reg.lower, 10.0 * u.Hz)
    assert_quantity_allclose(reg.upper, 15.5 * u.Hz)

    # Move the Subset.
    subset_plugin.set_center(10, update=True)
    subsets = cubeviz_helper._app.get_subsets(spectral_only=True)
    reg = subsets.get('Subset 1')
    assert_quantity_allclose(reg.lower, 7.25 * u.Hz)
    assert_quantity_allclose(reg.upper, 12.75 * u.Hz)


def test_disjoint_spectral_subset(cubeviz_helper, spectral_cube_wcs):
    subset_plugin = cubeviz_helper.plugins['Subset Tools']._obj
    data = Spectrum(flux=np.ones((128, 128, 256)) * u.nJy, wcs=spectral_cube_wcs)
    cubeviz_helper.load_data(data, data_label="Test Flux")

    spectral_axis_unit = u.Unit(cubeviz_helper.plugins['Unit Conversion'].spectral_unit.selected)
    subset_plugin.import_region(SpectralRegion(5 * spectral_axis_unit, 15.5 * spectral_axis_unit))
    subset_plugin.import_region(SpectralRegion(30 * spectral_axis_unit, 35 * spectral_axis_unit),
                                edit_subset='Subset 1',
                                combination_mode='or')
    subset_plugin.subset.selected = 'Subset 1'

    reg = cubeviz_helper._app.get_subsets('Subset 1')

    assert len(reg) == 2
    assert isinstance(reg, SpectralRegion)
    assert_quantity_allclose(reg[0].lower, 5.0*u.Hz)
    assert_quantity_allclose(reg[0].upper, 15.5*u.Hz)
    assert_quantity_allclose(reg[1].lower, 30.0*u.Hz)
    assert_quantity_allclose(reg[1].upper, 35.0*u.Hz)

    assert subset_plugin.subset_selected == "Subset 1"
    assert subset_plugin.subset_types == ["Range", "Range"]
    assert subset_plugin.glue_state_types == ["RangeSubsetState", "OrState"]

    # Make sure that certain things are not possible because we are
    # dealing with a composite spectral subset
    subset_plugin.set_center(99, update=True)   # This is no-op
    assert subset_plugin.get_center() is None

    for key in ("orig", "value"):
        assert subset_plugin._get_value_from_subset_definition(1, "Lower bound", key) == 30
        assert subset_plugin._get_value_from_subset_definition(1, "Upper bound", key) == 35
        assert subset_plugin._get_value_from_subset_definition(0, "Lower bound", key) == 5
        assert subset_plugin._get_value_from_subset_definition(0, "Upper bound", key) == 15.5

    # We will now update one of the bounds of the composite subset
    subset_plugin._set_value_in_subset_definition(1, "Lower bound", "value", 25)
    subset_plugin.vue_update_subset()
    assert subset_plugin._get_value_from_subset_definition(1, "Lower bound", "value") == 25
    assert subset_plugin._get_value_from_subset_definition(1, "Lower bound", "orig") == 25

    reg = cubeviz_helper._app.get_subsets('Subset 1')
    assert_quantity_allclose(reg[1].lower, 25.0*u.Hz)  # It is now the updated value


def test_composite_region_from_subset_3d(cubeviz_helper):
    cubeviz_helper.load_data(np.ones((128, 128, 10)), data_label='Test 3D Flux')

    subset_plugin = cubeviz_helper.plugins['Subset Tools']
    subset_plugin.import_region(CircularROI(xc=25, yc=25, radius=5))

    reg = cubeviz_helper._app.get_subsets("Subset 1")
    circle1 = CirclePixelRegion(center=PixCoord(x=25, y=25), radius=5)
    assert reg[-1] == {'name': 'CircularROI', 'glue_state': 'RoiSubsetState', 'region': circle1,
                       'sky_region': None, 'subset_state': reg[-1]['subset_state']}

    subset_plugin.import_region(RectangularROI(25, 30, 25, 30), edit_subset='Subset 1',
                                combination_mode='andnot')

    reg = cubeviz_helper._app.get_subsets("Subset 1")
    rectangle1 = RectanglePixelRegion(center=PixCoord(x=27.5, y=27.5),
                                      width=5, height=5, angle=0.0 * u.deg)
    assert reg[-1] == {'name': 'RectangularROI', 'glue_state': 'AndNotState', 'region': rectangle1,
                       'sky_region': None, 'subset_state': reg[-1]['subset_state']}

    subset_plugin.import_region(EllipticalROI(xc=30, yc=30, radius_x=3, radius_y=6),
                                edit_subset='Subset 1',
                                combination_mode='or')

    reg = cubeviz_helper._app.get_subsets("Subset 1")
    ellipse1 = EllipsePixelRegion(center=PixCoord(x=30, y=30),
                                  width=6, height=12, angle=0.0 * u.deg)
    assert reg[-1] == {'name': 'EllipticalROI', 'glue_state': 'OrState', 'region': ellipse1,
                       'sky_region': None, 'subset_state': reg[-1]['subset_state']}

    subset_plugin.import_region(RectangularROI(20, 25, 20, 25), edit_subset='Subset 1',
                                combination_mode='and')

    reg = cubeviz_helper._app.get_subsets("Subset 1")
    rectangle2 = RectanglePixelRegion(center=PixCoord(x=22.5, y=22.5),
                                      width=5, height=5, angle=0.0 * u.deg)
    assert reg[-1] == {'name': 'RectangularROI', 'glue_state': 'AndState', 'region': rectangle2,
                       'sky_region': None, 'subset_state': reg[-1]['subset_state']}

    subset_plugin.import_region(CircularROI(xc=21, yc=24, radius=1), edit_subset='Subset 1',
                                combination_mode='andnot')
    subset_plugin.subset.selected = 'Subset 1'

    reg = cubeviz_helper._app.get_subsets("Subset 1")
    circle2 = CirclePixelRegion(center=PixCoord(x=21, y=24), radius=1)
    assert reg[-1] == {'name': 'CircularROI', 'glue_state': 'AndNotState', 'region': circle2,
                       'sky_region': None, 'subset_state': reg[-1]['subset_state']}

    subset_plugin = cubeviz_helper._app.get_tray_item_from_name('g-subset-tools')
    assert subset_plugin.subset_selected == "Subset 1"
    assert subset_plugin.subset_types == ['CircularROI', 'RectangularROI', 'EllipticalROI',
                                          'RectangularROI', 'CircularROI']
    assert subset_plugin.glue_state_types == ['AndState', 'AndNotState',
                                              'OrState', 'AndState', 'AndNotState']


def test_composite_region_with_consecutive_and_not_states(cubeviz_helper):
    cubeviz_helper.load_data(np.ones((128, 128, 10)), data_label='Test 3D Flux')
    subset_plugin = cubeviz_helper.plugins['Subset Tools']._obj

    viewer = cubeviz_helper._app.get_viewer('flux-viewer')

    subset_plugin.import_region(CircularROI(xc=25, yc=25, radius=5))
    reg = cubeviz_helper._app.get_subsets("Subset 1")
    circle1 = CirclePixelRegion(center=PixCoord(x=25, y=25), radius=5)
    assert reg[-1] == {'name': 'CircularROI', 'glue_state': 'RoiSubsetState', 'region': circle1,
                       'sky_region': None, 'subset_state': reg[-1]['subset_state']}

    subset_plugin.import_region(RectangularROI(25, 30, 25, 30), edit_subset='Subset 1',
                                combination_mode='andnot')
    reg = cubeviz_helper._app.get_subsets("Subset 1")
    rectangle1 = RectanglePixelRegion(center=PixCoord(x=27.5, y=27.5),
                                      width=5, height=5, angle=0.0 * u.deg)
    assert reg[-1] == {'name': 'RectangularROI', 'glue_state': 'AndNotState', 'region': rectangle1,
                       'sky_region': None, 'subset_state': reg[-1]['subset_state']}

    subset_plugin.import_region(EllipticalROI(xc=30, yc=30, radius_x=3, radius_y=6),
                                edit_subset='Subset 1',
                                combination_mode='andnot')
    subset_plugin.subset.selected = 'Subset 1'

    reg = cubeviz_helper._app.get_subsets("Subset 1")
    ellipse1 = EllipsePixelRegion(center=PixCoord(x=30, y=30),
                                  width=6, height=12, angle=0.0 * u.deg)
    assert reg[-1] == {'name': 'EllipticalROI', 'glue_state': 'AndNotState', 'region': ellipse1,
                       'sky_region': None, 'subset_state': reg[-1]['subset_state']}

    regions_list = cubeviz_helper._app.get_subsets("Subset 1", object_only=True)
    assert len(regions_list) == 3
    assert regions_list[-1].width == 6

    regions_list = cubeviz_helper._app.get_subsets("Subset 1", spatial_only=True,
                                                   object_only=True)
    assert len(regions_list) == 3
    assert regions_list[-1].width == 6

    spatial_list = cubeviz_helper._app.get_subsets("Subset 1", spatial_only=True)
    assert len(spatial_list) == 3

    assert subset_plugin.subset_selected == "Subset 1"
    assert subset_plugin.subset_types == ['CircularROI', 'RectangularROI', 'EllipticalROI']
    assert subset_plugin.glue_state_types == ['AndState', 'AndNotState', 'AndNotState']

    # This should be prevented since radius must be positive
    subset_plugin._set_value_in_subset_definition(0, "Radius", "value", 0)
    subset_plugin.vue_update_subset()

    # This should also be prevented since a rectangle must have positive width
    # and length
    subset_plugin._set_value_in_subset_definition(1, "Xmin", "value", 0)
    subset_plugin._set_value_in_subset_definition(1, "Xmax", "value", 0)
    subset_plugin.vue_update_subset()

    # Make sure changes were not propagated
    reg = cubeviz_helper._app.get_subsets("Subset 1")
    assert reg[0]['subset_state'].roi.radius == 5
    assert reg[1]['subset_state'].roi.xmin == 25
    assert reg[1]['subset_state'].roi.xmax == 30

    for layer in viewer.state.layers:
        if isinstance(layer.layer, GroupedSubset):
            assert get_subset_type(layer.layer.subset_state) == 'spatial'


def test_composite_region_with_imviz(imviz_helper, image_2d_wcs):
    arr = NDData(np.ones((10, 10)), wcs=image_2d_wcs)
    subset_plugin = imviz_helper.plugins['Subset Tools']._obj
    data_label = 'image-data'
    imviz_helper.load_data(arr, data_label=data_label, show_in_viewer=True)
    subset_plugin.import_region(CircularROI(xc=5, yc=5, radius=2))
    reg = imviz_helper._app.get_subsets("Subset 1", include_sky_region=True)
    circle1 = CirclePixelRegion(center=PixCoord(x=5, y=5), radius=2)
    assert reg[-1] == {'name': 'CircularROI', 'glue_state': 'RoiSubsetState', 'region': circle1,
                       'sky_region': circle1.to_sky(image_2d_wcs),
                       'subset_state': reg[-1]['subset_state']}

    subset_plugin.import_region(RectangularROI(xmin=2, xmax=4, ymin=2, ymax=4),
                                edit_subset='Subset 1',
                                combination_mode='andnot')
    reg = imviz_helper._app.get_subsets("Subset 1", include_sky_region=True)
    rectangle1 = RectanglePixelRegion(center=PixCoord(x=3, y=3),
                                      width=2, height=2, angle=0.0 * u.deg)
    assert reg[-1] == {'name': 'RectangularROI', 'glue_state': 'AndNotState', 'region': rectangle1,
                       'sky_region': rectangle1.to_sky(image_2d_wcs),
                       'subset_state': reg[-1]['subset_state']}

    subset_plugin.import_region(EllipticalROI(xc=3, yc=3, radius_x=3, radius_y=6),
                                edit_subset='Subset 1',
                                combination_mode='andnot')
    reg = imviz_helper._app.get_subsets("Subset 1", include_sky_region=True)
    ellipse1 = EllipsePixelRegion(center=PixCoord(x=3.0, y=3.0),
                                  width=6.0, height=12.0,
                                  angle=0.0 * u.deg)
    assert reg[-1]['name'] == 'EllipticalROI'
    assert reg[-1]['glue_state'] == 'AndNotState'
    assert_quantity_allclose(reg[-1]['region'].center.x, ellipse1.center.x)
    assert_quantity_allclose(reg[-1]['region'].center.y, ellipse1.center.y)
    assert_quantity_allclose(reg[-1]['region'].width, ellipse1.width)
    assert_quantity_allclose(reg[-1]['region'].height, ellipse1.height)
    # regions 0.13 returns 360 instead of 0 now
    assert (np.isclose(reg[-1]['region'].angle.value - 360, ellipse1.angle.value, atol=1e-7) or
            np.isclose(reg[-1]['region'].angle.value, ellipse1.angle.value, atol=1e-7))

    expected_sky = ellipse1.to_sky(image_2d_wcs)
    assert_quantity_allclose(reg[-1]['sky_region'].center.ra, expected_sky.center.ra)
    assert_quantity_allclose(reg[-1]['sky_region'].center.dec, expected_sky.center.dec)
    assert_quantity_allclose(reg[-1]['sky_region'].width, expected_sky.width)
    assert_quantity_allclose(reg[-1]['sky_region'].height, expected_sky.height)
    assert_quantity_allclose(reg[-1]['sky_region'].angle, expected_sky.angle)

    subset_plugin.combination_mode.selected = 'or'
    subset_plugin.import_region(CircularAnnulusROI(xc=5, yc=5, inner_radius=2.5, outer_radius=5),
                                edit_subset='Subset 1',
                                combination_mode='or')
    subset_plugin.subset.selected = 'Subset 1'

    reg = imviz_helper._app.get_subsets("Subset 1", include_sky_region=True)
    ann1 = CircleAnnulusPixelRegion(center=PixCoord(x=5, y=5), inner_radius=2.5, outer_radius=5)
    assert reg[-1] == {'name': 'CircularAnnulusROI', 'glue_state': 'OrState', 'region': ann1,
                       'sky_region': ann1.to_sky(image_2d_wcs),
                       'subset_state': reg[-1]['subset_state']}

    assert subset_plugin.subset_selected == "Subset 1"
    assert subset_plugin.subset_types == ['CircularROI', 'RectangularROI', 'EllipticalROI',
                                          'CircularAnnulusROI']
    assert subset_plugin.glue_state_types == ['AndState', 'AndNotState', 'AndNotState', 'OrState']


def test_recenter_linked_by_wcs(imviz_helper):
    """Similar test case as TestAdvancedAperPhot.
    Images are only aligned if linked by WCS.
    """
    # Reference image
    imviz_helper.load_data(get_pkg_data_filename(
        'data/gauss100_fits_wcs.fits', package='jdaviz.configs.imviz.tests'))
    # Different pixel scale
    imviz_helper.load_data(get_pkg_data_filename(
        'data/gauss100_fits_wcs_block_reduced.fits', package='jdaviz.configs.imviz.tests'))

    # Link them by WCS
    imviz_helper.link_data(align_by='wcs')
    w = imviz_helper._app.data_collection[0].coords

    # This rectangle is over a real object in reference image but
    # only the last row in the second image if linked by pixel.
    imviz_helper.plugins['Subset Tools'].import_region(
        RectanglePixelRegion(center=PixCoord(x=229, y=152), width=17, height=7).to_sky(w))

    subset_plugin = imviz_helper.plugins['Subset Tools']
    subset_plugin.subset = "Subset 1"
    subset_plugin.recenter_dataset = "gauss100_fits_wcs_block_reduced[PRIMARY,1]"

    # Do it a few times to converge.
    for _ in range(5):
        subset_plugin.recenter()

    # If handled correctly, it won't change much.
    # But if not, it move down by 7 pix or so (229.05, 145.92) and fails the test.
    xy = imviz_helper.default_viewer._obj.glue_viewer._get_real_xy(
        imviz_helper._app.data_collection[0], *subset_plugin.get_center())[:2]
    assert_allclose(xy, (229.067822, 152.371943))

    # Now create a new subset that has a source in the corner and test
    # recentering with multiselect.
    subset_plugin.import_region(
        CirclePixelRegion(center=PixCoord(x=145, y=175), radius=17).to_sky(w))
    subset_plugin._obj.multiselect = True
    subset_plugin._obj.subset_selected = ["Subset 1", "Subset 2"]

    # Do it a few times to converge.
    for _ in range(5):
        subset_plugin._obj.recenter()

    xy = imviz_helper.default_viewer._obj.glue_viewer._get_real_xy(
        imviz_helper._app.data_collection[0], *subset_plugin.get_center("Subset 2"))[:2]
    assert_allclose(xy, (145.593022, 172.515541))

    with pytest.raises(ValueError, match="Please include subset_name in"):
        subset_plugin.get_center()
    with pytest.raises(ValueError, match="Please include subset_name in"):
        subset_plugin.set_center((150, 200))


def test_with_invalid_subset_name(cubeviz_helper):
    subset_name = "Test"
    with pytest.raises(ValueError, match=f'{subset_name} not in '):
        cubeviz_helper._app.get_subsets(subset_name=subset_name)


def test_composite_region_from_subset_2d(specviz_helper, spectrum1d):
    specviz_helper.load_data(spectrum1d)
    viewer = specviz_helper._app.get_viewer(specviz_helper._default_spectrum_viewer_reference_name)
    subset_plugin = specviz_helper.plugins['Subset Tools']._obj

    subset1 = SpectralRegion(6000 * spectrum1d.spectral_axis.unit,
                             7000 * spectrum1d.spectral_axis.unit)
    subset_plugin.import_region(subset1)
    reg = specviz_helper._app.get_subsets("Subset 1", simplify_spectral=False)

    assert reg[-1]['region'].lower == subset1.lower and reg[-1]['region'].upper == subset1.upper
    assert reg[-1]['glue_state'] == 'RangeSubsetState'

    subset1 = SpectralRegion(6500 * spectrum1d.spectral_axis.unit,
                             6800 * spectrum1d.spectral_axis.unit)
    subset_plugin.import_region(subset1, edit_subset='Subset 1',
                                combination_mode='andnot')
    reg = specviz_helper._app.get_subsets("Subset 1", simplify_spectral=False)

    assert reg[-1]['region'].lower == subset1.lower and reg[-1]['region'].upper == subset1.upper
    assert reg[-1]['glue_state'] == 'AndNotState'

    subset1 = SpectralRegion(7200 * spectrum1d.spectral_axis.unit,
                             7800 * spectrum1d.spectral_axis.unit)
    subset_plugin.import_region(subset1, edit_subset='Subset 1',
                                combination_mode='or')

    reg = specviz_helper._app.get_subsets("Subset 1", simplify_spectral=False)

    assert reg[-1]['region'].lower == subset1.lower and reg[-1]['region'].upper == subset1.upper
    assert reg[-1]['glue_state'] == 'OrState'

    subset1 = SpectralRegion(6800 * spectrum1d.spectral_axis.unit,
                             7500 * spectrum1d.spectral_axis.unit)
    subset_plugin.import_region(subset1, edit_subset='Subset 1',
                                combination_mode='and')
    subset_plugin.subset.selected = 'Subset 1'

    reg = specviz_helper._app.get_subsets("Subset 1", simplify_spectral=False)

    assert reg[-1]['region'].lower == subset1.lower and reg[-1]['region'].upper == subset1.upper
    assert reg[-1]['glue_state'] == 'AndState'

    assert subset_plugin.subset_selected == "Subset 1"
    assert subset_plugin.subset_types == ['Range', 'Range', 'Range', 'Range']
    assert subset_plugin.glue_state_types == ['AndState', 'AndNotState', 'OrState', 'AndState']

    subset_plugin.simplify_subset()
    assert subset_plugin.glue_state_types == ["RangeSubsetState", "OrState"]

    for layer in viewer.state.layers:
        if isinstance(layer.layer, GroupedSubset):
            assert get_subset_type(layer.layer.subset_state) == 'spectral'


def test_edit_composite_spectral_subset(specviz_helper, spectrum1d):
    specviz_helper.load_data(spectrum1d)
    subset_plugin = specviz_helper.plugins['Subset Tools']._obj

    unit = spectrum1d.spectral_axis.unit
    subset = [SpectralRegion(6200 * unit, 6800 * unit),
              SpectralRegion(7200 * unit, 7600 * unit),
              SpectralRegion(6200 * unit, 7600 * unit)]
    mode = ['new', 'or', 'xor']
    subset_plugin.import_region(region=subset, combination_mode=mode)
    subset_plugin.subset.selected = 'Subset 1'

    reg = specviz_helper._app.get_subsets("Subset 1")
    assert reg.lower.value == 6800 and reg.upper.value == 7200

    # We will now update one of the bounds of the composite subset
    subset_plugin._set_value_in_subset_definition(0, "Lower bound", "value", 6000)
    subset_plugin.vue_update_subset()

    # Since we updated one of the Range objects and it's lower bound
    # is now lower than the XOR region bound, the region from 6000 to
    # 6200 should now be visible in the viewer.
    reg = specviz_helper._app.get_subsets("Subset 1")
    assert reg[0].lower.value == 6000 and reg[0].upper.value == 6200
    assert reg[1].lower.value == 6800 and reg[1].upper.value == 7200

    # This makes it so that only spectral regions within this bound
    # are visible, so the API should reflect that.
    subset_plugin.import_region(SpectralRegion(6600 * unit, 7400 * unit), edit_subset='Subset 1',
                                combination_mode='and')

    reg = specviz_helper._app.get_subsets("Subset 1")
    assert reg.lower.value == 6800 and reg[0].upper.value == 7200

    # This should be prevented by the _check_inputs method
    subset_plugin._set_value_in_subset_definition(0, "Lower bound", "value", 8000)
    subset_plugin.vue_update_subset()
    reg2 = specviz_helper._app.get_subsets("Subset 1")
    assert reg.lower.value == reg2.lower.value
    assert reg.upper.value == reg2.upper.value

    assert subset_plugin.can_simplify

    subset_plugin.import_region(SpectralRegion(7800 * unit, 8000 * unit), edit_subset='Subset 1',
                                combination_mode='and')
    with pytest.raises(ValueError, match="AND mode should overlap with existing subset"):
        specviz_helper._app.get_subsets("Subset 1")


def test_composite_spectral_with_xor(specviz_helper, spectrum1d):
    specviz_helper.load_data(spectrum1d)

    subset_plugin = specviz_helper.plugins['Subset Tools']

    unit = spectrum1d.spectral_axis.unit
    subset = [SpectralRegion(6200 * unit, 6800 * unit),
              SpectralRegion(7200 * unit, 7600 * unit),
              SpectralRegion(6100 * unit, 7600 * unit)]
    mode = ['new', 'or', 'xor']
    subset_plugin.import_region(region=subset, combination_mode=mode)

    reg = specviz_helper._app.get_subsets("Subset 1")

    assert reg[0].lower.value == 6100 and reg[0].upper.value == 6200
    assert reg[1].lower.value == 6800 and reg[1].upper.value == 7200

    subset = [SpectralRegion(7000 * unit, 7200 * unit),
              SpectralRegion(7100 * unit, 7300 * unit),
              SpectralRegion(6900 * unit, 7105 * unit)]
    mode = ['new', 'xor', 'or']
    subset_plugin.import_region(region=subset, combination_mode=mode)

    reg = specviz_helper._app.get_subsets("Subset 2")
    assert reg[0].lower.value == 6900 and reg[0].upper.value == 7105
    assert reg[1].lower.value == 7200 and reg[1].upper.value == 7300

    subset = [SpectralRegion(6000 * unit, 6500 * unit),
              SpectralRegion(6100 * unit, 6200 * unit)]
    mode = ['new', 'xor']
    subset_plugin.import_region(region=subset, combination_mode=mode)

    reg = specviz_helper._app.get_subsets("Subset 3")
    assert reg[0].lower.value == 6000 and reg[0].upper.value == 6100
    assert reg[1].lower.value == 6200 and reg[1].upper.value == 6500

    subset = [SpectralRegion(6100 * unit, 6200 * unit),
              SpectralRegion(6000 * unit, 6500 * unit)]
    mode = ['new', 'xor']
    subset_plugin.import_region(region=subset, combination_mode=mode)

    reg = specviz_helper._app.get_subsets("Subset 4")
    assert reg[0].lower.value == 6000 and reg[0].upper.value == 6100
    assert reg[1].lower.value == 6200 and reg[1].upper.value == 6500

    subset = [SpectralRegion(7500 * unit, 7600 * unit),
              SpectralRegion(6000 * unit, 6010 * unit)]
    mode = ['new', 'xor']
    subset_plugin.import_region(region=subset, combination_mode=mode)

    reg = specviz_helper._app.get_subsets("Subset 5")
    assert reg[0].lower.value == 6000 and reg[0].upper.value == 6010
    assert reg[1].lower.value == 7500 and reg[1].upper.value == 7600


def test_composite_spectral_with_xor_complicated(specviz_helper, spectrum1d):
    specviz_helper.load_data(spectrum1d)

    subset_plugin = specviz_helper.plugins['Subset Tools']

    unit = spectrum1d.spectral_axis.unit
    subset = [SpectralRegion(6100 * unit, 6700 * unit),
              SpectralRegion(6200 * unit, 6300 * unit),
              SpectralRegion(6050 * unit, 6800 * unit),
              SpectralRegion(7000 * unit, 7200 * unit),
              SpectralRegion(6010 * unit, 6020 * unit),
              SpectralRegion(6090 * unit, 6850 * unit)
              ]
    mode = ['new', 'andnot', 'xor', 'or', 'or', 'xor']
    subset_plugin.import_region(region=subset, combination_mode=mode)

    # (6100, 6200), (6300, 6700)
    # (6050, 6100), (6200, 6300), (6700, 6800)
    # (6050, 6100), (6200, 6300), (6700, 6800), (7000, 7200)
    # (6010, 6020), (6050, 6100), (6200, 6300), (6700, 6800), (7000, 7200)
    # (6010, 6020), (6050, 6090), (6100, 6200), (6300, 6700), (6800, 6850), (7000, 7200)

    reg = specviz_helper._app.get_subsets("Subset 1")
    assert reg[0].lower.value == 6010 and reg[0].upper.value == 6020
    assert reg[1].lower.value == 6050 and reg[1].upper.value == 6090
    assert reg[2].lower.value == 6100 and reg[2].upper.value == 6200
    assert reg[3].lower.value == 6300 and reg[3].upper.value == 6700
    assert reg[4].lower.value == 6800 and reg[4].upper.value == 6850
    assert reg[5].lower.value == 7000 and reg[5].upper.value == 7200


def test_overlapping_spectral_regions(specviz_helper, spectrum1d):
    specviz_helper.load_data(spectrum1d)
    subset_plugin = specviz_helper.plugins['Subset Tools']._obj
    unit = spectrum1d.spectral_axis.unit
    subset = [SpectralRegion(6400 * unit, 7400 * unit),
              SpectralRegion(6600 * unit, 7200 * unit),
              SpectralRegion(6600 * unit, 7300 * unit)]
    mode = ['new', 'andnot', 'or']
    subset_plugin.import_region(region=subset, combination_mode=mode)
    subset_plugin.subset.selected = 'Subset 1'

    assert subset_plugin.can_simplify
    subset_plugin.simplify_subset()

    reg = specviz_helper._app.get_subsets("Subset 1")
    assert reg.lower.value == 6400 and reg.upper.value == 7400


def test_only_overlapping_spectral_regions(specviz_helper, spectrum1d):
    specviz_helper.load_data(spectrum1d)
    subset_plugin = specviz_helper.plugins['Subset Tools']._obj
    unit = spectrum1d.spectral_axis.unit
    subset_plugin.import_region(SpectralRegion(6400 * unit, 6600 * unit))

    assert specviz_helper._app.is_there_overlap_spectral_subset("Subset 1") is False

    regions = [SpectralRegion(7000 * unit, 7400 * unit), SpectralRegion(6600 * unit, 7300 * unit),
               SpectralRegion(7600 * unit, 7800 * unit)]
    subset_plugin.import_region(regions, edit_subset='Subset 1', combination_mode='or')
    subset_plugin.subset.selected = 'Subset 1'

    assert subset_plugin.can_simplify
    subset_plugin.simplify_subset()

    reg = specviz_helper._app.get_subsets("Subset 1")
    assert reg[0].lower.value == 6400 and reg[0].upper.value == 7400
    assert reg[1].lower.value == 7600 and reg[1].upper.value == 7800


def test_overlapping_in_specviz2d(specviz2d_helper, mos_spectrum2d):
    specviz2d_helper.load_data(spectrum_2d=mos_spectrum2d)

    subset_plugin = specviz2d_helper.plugins['Subset Tools']._obj
    unit = mos_spectrum2d.spectral_axis.unit

    subset_plugin.import_region(SpectralRegion(6400 * unit, 7400 * unit))
    subset_plugin.import_region(SpectralRegion(6600 * unit, 7200 * unit), edit_subset='Subset 1',
                                combination_mode='andnot')
    subset_plugin.import_region(SpectralRegion(6600 * unit, 7300 * unit), edit_subset='Subset 1',
                                combination_mode='or')
    subset_plugin.subset.selected = 'Subset 1'

    assert subset_plugin.can_simplify
    subset_plugin.simplify_subset()

    reg = specviz2d_helper._app.get_subsets("Subset 1")
    assert reg.lower.value == 6400 and reg.upper.value == 7400


def test_only_overlapping_in_specviz2d(specviz2d_helper, mos_spectrum2d):
    specviz2d_helper.load_data(spectrum_2d=mos_spectrum2d)

    subset_plugin = specviz2d_helper.plugins['Subset Tools']._obj
    unit = mos_spectrum2d.spectral_axis.unit

    subset_plugin.import_region(SpectralRegion(6400 * unit, 6600 * unit))
    subset_plugin.import_region(SpectralRegion(7000 * unit, 7400 * unit),
                                edit_subset='Subset 1', combination_mode='or')
    subset_plugin.import_region(SpectralRegion(6600 * unit, 7300 * unit),
                                edit_subset='Subset 1', combination_mode='or')
    subset_plugin.import_region(SpectralRegion(7600 * unit, 7800 * unit),
                                edit_subset='Subset 1', combination_mode='or')
    subset_plugin.subset.selected = 'Subset 1'

    assert subset_plugin.can_simplify
    subset_plugin.simplify_subset()

    reg = specviz2d_helper._app.get_subsets("Subset 1")
    assert reg[0].lower.value == 6400 and reg[0].upper.value == 7400
    assert reg[1].lower.value == 7600 and reg[1].upper.value == 7800


@pytest.mark.remote_data
def test_draw2d_linking_specviz2d(specviz2d_helper):
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore")
        fn = download_file('https://stsci.box.com/shared/static/exnkul627fcuhy5akf2gswytud5tazmw.fits', cache=True)  # noqa
        specviz2d_helper.load_data(fn, cache=True)

    viewer_1d = specviz2d_helper._app.get_viewer(
        specviz2d_helper._default_spectrum_viewer_reference_name)
    viewer_2d = specviz2d_helper._app.get_viewer(
        specviz2d_helper._default_spectrum_2d_viewer_reference_name)

    # create subset in 2d viewer,  want data in 1d viewer
    viewer_2d.apply_roi(XRangeROI(300, 350))
    subset_drawn_2d = viewer_1d.native_marks[-1]

    # get x and y components to compute subset mask
    subset_x1 = subset_drawn_2d.y
    subset_x2 = subset_drawn_2d.x

    subset_mask = subset_x2[np.isfinite(subset_x1)]
    min_value_subset = np.min(subset_mask)
    max_value_subset = np.max(subset_mask)

    data = viewer_1d.native_marks[0]
    data_x1 = data.y
    data_x2 = data.x

    # get min/max of data to compare to min max of subset mask
    data_mask = data_x2[np.isfinite(data_x1)]
    min_value_data = np.min(data_mask)
    max_value_data = np.max(data_mask)

    assert min_value_data <= min_value_subset <= max_value_data \
        and min_value_data <= max_value_subset <= max_value_data, \
        f"Subset range ({min_value_subset}, {max_value_subset}) is outside data range ({min_value_data}, {max_value_data})"  # noqa


def test_multi_mask_subset(specviz_helper, spectrum1d):
    specviz_helper.load_data(spectrum1d)
    subset_plugin = specviz_helper.plugins['Subset Tools']._obj
    unit = spectrum1d.spectral_axis.unit
    subset_plugin.import_region(SpectralRegion(6200 * unit, 6800 * unit))
    subset_plugin.subset.selected = 'Subset 1'

    subset_plugin.can_freeze = True
    subset_plugin.vue_freeze_subset()

    reg = specviz_helper._app.get_subsets()
    assert reg["Subset 1"][0]["region"] == 3
    assert isinstance(reg["Subset 1"][0]["subset_state"], MultiMaskSubsetState)

    subset_plugin.import_region(SpectralRegion(7200 * unit, 7600 * unit),
                                edit_subset='Subset 1', combination_mode='or')

    # Simplify subset ignores Mask subsets
    reg = specviz_helper._app.get_subsets()
    assert (reg["Subset 1"].lower.value == 7200
            and reg["Subset 1"].upper.value == 7600)

    # If we set simplify to False, we see all subregions
    reg = specviz_helper._app.get_subsets(simplify_spectral=False)
    assert (reg["Subset 1"][1]["region"].lower.value == 7200
            and reg["Subset 1"][1]["region"].upper.value == 7600)
    assert reg["Subset 1"][0]["region"] == 3
    assert subset_plugin.can_simplify is False

    # If we freeze again, all subregions become a Mask subset object
    subset_plugin.vue_freeze_subset()
    reg = specviz_helper._app.get_subsets()
    assert reg["Subset 1"][0]["region"] == 5

    # When freezing an AndNot state, the number of mask values should decrease
    subset_plugin.import_region(SpectralRegion(6600 * unit, 7200 * unit),
                                edit_subset='Subset 1', combination_mode='andnot')

    reg = specviz_helper._app.get_subsets(simplify_spectral=False)
    assert (reg["Subset 1"][1]["region"].lower.value == 6600
            and reg["Subset 1"][1]["region"].upper.value == 7200)
    assert reg["Subset 1"][0]["region"] == 5

    subset_plugin.vue_freeze_subset()
    reg = specviz_helper._app.get_subsets()
    assert reg["Subset 1"][0]["region"] == 4


@pytest.mark.parametrize('helper_name', ['cubeviz_helper', 'deconfigged_helper'])
def test_delete_subsets_toolbar_selection(helper_name, spectral_cube_wcs, request):
    """
    Test that the toolbar selections get reset when the subset being actively edited gets deleted.
    """
    helper = request.getfixturevalue(helper_name)
    data = Spectrum(flux=np.ones((128, 128, 256)) * u.nJy, wcs=spectral_cube_wcs)
    helper.load(data, data_label="Test Flux")
    dc = helper._app.data_collection

    if helper_name == 'cubeviz_helper':
        spectrum_viewer = helper._app.get_viewer("spectrum-viewer")
        flux_viewer = helper._app.get_viewer("flux-viewer")
    else:
        spectrum_viewer = helper.viewers['1D Spectrum']._obj.glue_viewer
        flux_viewer = helper.viewers['3D Spectrum']._obj.glue_viewer

    subset_plugin = helper.plugins['Subset Tools']
    unit = u.Unit(helper.plugins['Unit Conversion'].spectral_unit.selected)
    subset_plugin.import_region(SpectralRegion(6200 * unit, 6800 * unit))

    dc.remove_subset_group(dc.subset_groups[0])

    assert spectrum_viewer.toolbar.active_tool_id == "jdaviz:selectslice"

    flux_viewer.toolbar.select_tool("bqplot:rectangle")
    subset_plugin.import_region(RectangularROI(1, 3.5, -0.2, 3.3))
    assert flux_viewer.toolbar.active_tool_id == "bqplot:rectangle"

    dc.remove_subset_group(dc.subset_groups[0])

    assert flux_viewer.toolbar.active_tool is None
    assert flux_viewer.toolbar.active_tool_id is None


@pytest.mark.parametrize('helper_name', ['cubeviz_helper', 'deconfigged_helper'])
def test_delete_subsets_app_api(helper_name, spectral_cube_wcs, request):
    """Test app.delete_subsets."""
    helper = request.getfixturevalue(helper_name)

    data = Spectrum(flux=np.ones((128, 128, 256)) * u.nJy, wcs=spectral_cube_wcs)
    helper.load(data, data_label="Test Flux")
    dc = helper._app.data_collection
    subset_plugin = helper.plugins['Subset Tools']
    unit = u.Unit(helper.plugins['Unit Conversion'].spectral_unit.selected)

    # spectral and spatial region to be loaded as subsets
    spectral = SpectralRegion(6200 * unit, 6800 * unit)
    spatial = CirclePixelRegion(center=PixCoord(x=25, y=25), radius=5)

    # add one spatial and one spectral subset
    subset_plugin.import_region([spectral, spatial])
    assert len(dc.subset_groups) == 2  # initially 2 subsets
    helper._app.delete_subsets()  # no args, will delete all subsets
    assert len(dc.subset_groups) == 0  # after delete all

    # re-add both subsets, test deletion while specifying single label
    subset_plugin.import_region([spectral, spatial])
    assert len(dc.subset_groups) == 2
    helper._app.delete_subsets('Subset 3')
    assert len(dc.subset_groups) == 1
    assert dc.subset_groups[0].label == 'Subset 4'  # Subset 4 should remain

    # same as previous scenario, but single label is in list
    assert len(dc.subset_groups) == 1
    helper._app.delete_subsets(['Subset 4'])
    assert len(dc.subset_groups) == 0  # now no subsets remain

    # re-add both subsets, test deletion while specifying list of labels
    subset_plugin.import_region([spectral, spatial])
    assert len(dc.subset_groups) == 2
    helper._app.delete_subsets(['Subset 5', 'Subset 6'])
    assert len(dc.subset_groups) == 0  # both should have been deleted

    # test that the proper error is raised for non-existent subsets
    match_str = r'not in data collection, can not delete\.'
    with pytest.raises(ValueError, match='Subset 5 ' + match_str):
        helper._app.delete_subsets(['Subset 5'])

    with pytest.raises(ValueError, match='Subset 5, Subset 6 ' + match_str):
        helper._app.delete_subsets(['Subset 5', 'Subset 6'])


class TestRegionsFromSubsets:
    """Tests for obtaining Sky Regions from subsets."""

    def test_get_regions_from_subsets_cubeviz(self, cubeviz_helper, spectral_cube_wcs):
        """ Basic tests for retrieving Sky Regions from spatial subsets in Cubeviz.
        """
        data = Spectrum(flux=np.ones((128, 128, 256)) * u.nJy, wcs=spectral_cube_wcs)
        cubeviz_helper.load_data(data)

        # basic test, a single circular region
        subset_plugin = cubeviz_helper.plugins['Subset Tools']
        subset_plugin.import_region(CircularROI(25, 25, 10))
        subsets = cubeviz_helper._app.get_subsets(include_sky_region=True)
        sky_region = subsets['Subset 1'][0]['sky_region']
        assert isinstance(sky_region, CircleSkyRegion)
        assert_allclose(sky_region.center.ra.deg, 24.40786313)
        assert_allclose(sky_region.center.dec.deg, 22.45185308)
        if IS_REGIONS_0_11_OR_OLDER:
            assert_allclose(sky_region.radius.arcsec, 28001.08106569353)
        elif IS_BETWEEN_REGIONS_0_11_0_12:
            assert_allclose(sky_region.radius.arcsec, 27843.243375)
        elif IS_REGIONS_NEWER_THAN_0_12:
            assert_allclose(sky_region.radius.arcsec, 27794.327242)
        else:
            raise Exception(f'sky region radius value: {sky_region.radius.arcsec}. '
                            f'Check the regions package version, this test may need to be updated.')

        # and that it is None when not specified
        subsets = cubeviz_helper._app.get_subsets()
        assert subsets['Subset 1'][0]['sky_region'] is None

        # now test a composite subset, each component should have a sky region
        subset_plugin.import_region(CircularROI(30, 30, 10),
                                    edit_subset='Subset 1', combination_mode='and')

        subsets = cubeviz_helper._app.get_subsets(include_sky_region=True)
        assert len(subsets['Subset 1']) == 2
        sky_region_0 = subsets['Subset 1'][0]['sky_region']
        sky_region_1 = subsets['Subset 1'][1]['sky_region']
        assert_allclose(sky_region_0.center.ra.deg, 24.40786313)
        assert_allclose(sky_region_0.center.dec.deg, 22.45185308)
        if IS_REGIONS_0_11_OR_OLDER:
            assert_allclose(sky_region_0.radius.arcsec, 28001.08106569353)
        elif IS_BETWEEN_REGIONS_0_11_0_12:
            assert_allclose(sky_region_0.radius.arcsec, 27843.243375)
        elif IS_REGIONS_NEWER_THAN_0_12:
            assert_allclose(sky_region_0.radius.arcsec, 27794.327242)
        else:
            raise Exception(f'sky region radius value: {sky_region_0.radius.arcsec}. '
                            f'Check the regions package version, this test may need to be updated.')
        assert_allclose(sky_region_1.center.ra.deg, 28.41569583)
        assert_allclose(sky_region_1.center.dec.deg, 25.44814949)
        if IS_REGIONS_0_11_OR_OLDER:
            assert_allclose(sky_region_1.radius.arcsec, 25816.498273)
        elif IS_BETWEEN_REGIONS_0_11_0_12:
            assert_allclose(sky_region_1.radius.arcsec, 25662.37978)
        elif IS_REGIONS_NEWER_THAN_0_12:
            assert_allclose(sky_region_1.radius.arcsec, 25478.764496)
        else:
            raise Exception(f'sky region radius value: {sky_region_1.radius.arcsec}. '
                            f'Check the regions package version, this test may need to be updated.')

        # and that they are both None when not specified
        subsets = cubeviz_helper._app.get_subsets()
        assert subsets['Subset 1'][0]['sky_region'] is None
        assert subsets['Subset 1'][1]['sky_region'] is None

    def test_get_regions_from_subsets_imviz(self, imviz_helper, spectral_cube_wcs):
        """ Basic tests for retrieving Sky Regions from subsets in Imviz.
        """

        # using cube WCS instead of 2d imaging wcs for consistancy with
        # cubeviz test. accessing just the spatial part of this.
        wcs = spectral_cube_wcs.celestial

        data = NDData(np.ones((128, 128)) * u.nJy, wcs=wcs)
        imviz_helper.load_data(data)

        # basic test, a single circular region
        subset_plugin = imviz_helper.plugins['Subset Tools']
        subset_plugin.import_region(CircularROI(25, 25, 10))
        subsets = imviz_helper._app.get_subsets(include_sky_region=True)
        sky_region = subsets['Subset 1'][0]['sky_region']
        assert isinstance(sky_region, CircleSkyRegion)
        assert_allclose(sky_region.center.ra.deg, 24.40786313)
        assert_allclose(sky_region.center.dec.deg, 22.45185308)
        if IS_REGIONS_0_11_OR_OLDER:
            assert_allclose(sky_region.radius.arcsec, 28001.08106569353)
        elif IS_BETWEEN_REGIONS_0_11_0_12:
            assert_allclose(sky_region.radius.arcsec, 27843.243375)
        elif IS_REGIONS_NEWER_THAN_0_12:
            assert_allclose(sky_region.radius.arcsec, 27794.327242)
        else:
            raise Exception(f'sky region radius value: {sky_region.radius.arcsec}. '
                            f'Check the regions package version, this test may need to be updated.')
        # now test a composite subset, each component should have a sky region
        subset_plugin .import_region(CircularROI(30, 30, 10),
                                     edit_subset='Subset 1',
                                     combination_mode='and')

        subsets = imviz_helper._app.get_subsets(include_sky_region=True)
        assert len(subsets['Subset 1']) == 2
        sky_region_0 = subsets['Subset 1'][0]['sky_region']
        sky_region_1 = subsets['Subset 1'][1]['sky_region']
        assert_allclose(sky_region_0.center.ra.deg, 24.40786313)
        assert_allclose(sky_region_0.center.dec.deg, 22.45185308)
        if IS_REGIONS_0_11_OR_OLDER:
            assert_allclose(sky_region_0.radius.arcsec, 28001.08106569353)
        elif IS_BETWEEN_REGIONS_0_11_0_12:
            assert_allclose(sky_region_0.radius.arcsec, 27843.243375)
        elif IS_REGIONS_NEWER_THAN_0_12:
            assert_allclose(sky_region_0.radius.arcsec, 27794.327242)
        else:
            raise Exception(f'sky region radius value: {sky_region_0.radius.arcsec}. '
                            f'Check the regions package version, this test may need to be updated.')
        assert_allclose(sky_region_1.center.ra.deg, 28.41569583)
        assert_allclose(sky_region_1.center.dec.deg, 25.44814949)
        if IS_REGIONS_0_11_OR_OLDER:
            assert_allclose(sky_region_1.radius.arcsec, 25816.498273)
        elif IS_BETWEEN_REGIONS_0_11_0_12:
            assert_allclose(sky_region_1.radius.arcsec, 25662.37978)
        elif IS_REGIONS_NEWER_THAN_0_12:
            assert_allclose(sky_region_1.radius.arcsec, 25478.764496)
        else:
            raise Exception(f'sky region radius value: {sky_region_1.radius.arcsec}. '
                            f'Check the regions package version, this test may need to be updated.')

    def test_no_wcs_sky_regions(self, imviz_helper):
        """ Make sure that if sky regions are requested and there is no WCS,
            that it returns None with no error.
        """

        data = NDData(np.ones((40, 40)) * u.nJy)
        imviz_helper.load_data(data)

        subset_plugin = imviz_helper.plugins['Subset Tools']
        subset_plugin.import_region(CircularROI(25, 25, 10))
        subsets = imviz_helper._app.get_subsets(include_sky_region=True)
        assert subsets['Subset 1'][0]['sky_region'] is None

    def test_subset_renaming(self, specviz_helper, spectrum1d):
        specviz_helper.load_data(spectrum1d, 'myfile')

        subset_plugin = specviz_helper.plugins['Subset Tools']
        subset_plugin.import_region(SpectralRegion(6200 * spectrum1d.spectral_axis.unit,
                                                   7200 * spectrum1d.spectral_axis.unit))
        get_data_no_sub = specviz_helper.datasets['myfile'].get_data()
        get_data_1 = specviz_helper.datasets['myfile'].get_data(spectral_subset='Subset 1')

        get_data_1_mask = np.where(~get_data_1.mask)

        # Retrieving data with no subset means mask is None
        assert get_data_no_sub.mask is None
        assert len(get_data_1_mask[0]) > 0

        # rename subset to 'diffname'
        subset_group = specviz_helper._app.data_collection.subset_groups
        subset_group[0].label = 'diffname'
        get_data_2 = specviz_helper.datasets['myfile'].get_data(spectral_subset='diffname')

        assert_quantity_allclose(get_data_1.flux, get_data_2.flux)
        assert_quantity_allclose(get_data_1.spectral_axis, get_data_2.spectral_axis)
        get_data_2_mask = np.where(~get_data_2.mask)
        assert (get_data_1_mask[0] == get_data_2_mask[0]).all()

        # when we officially implement subset renaming in jdaviz, we will want
        # to be aware of the case of naming subsets after existing data
        # and handle it appropriately
        subset_group = specviz_helper._app.data_collection.subset_groups
        subset_group[0].label = 'myfile'
        get_data_3 = specviz_helper.datasets['myfile'].get_data(spectral_subset='myfile')

        get_data_3_mask = np.where(~get_data_3.mask)
        assert (get_data_1_mask[0] == get_data_3_mask[0]).all()


@pytest.mark.parametrize('image_first', [True, False])
def test_spectral_subset_not_on_image(deconfigged_helper, mos_image, mos_spectrum2d, image_first):
    # A spectral subset should propagate between the 2D spectrum and its extracted
    # 1D spectrum, but never to an image, whose pixel axes are unrelated to the
    # dispersion/cross-dispersion pixel axes of the 2D spectrum.
    loads = [(mos_image, 'Image', 'img'), (mos_spectrum2d, '2D Spectrum', 's2d')]
    for data, fmt, label in (loads if image_first else loads[::-1]):
        deconfigged_helper.load(data, format=fmt, data_label=label)

    dc = deconfigged_helper._app.data_collection
    img = [d for d in dc if d.label.startswith('img')][0]
    s2d = dc['s2d']

    for link in dc.external_links:
        linked = {cid.parent for cid in link.cids1 + link.cids2}
        if {img, s2d}.issubset(linked):
            assert not any(deconfigged_helper._app._is_pixel_component(cid)
                           for cid in link.cids1 + link.cids2)

    sa = mos_spectrum2d.spectral_axis
    deconfigged_helper.plugins['Subset Tools'].import_region(SpectralRegion(sa[100], sa[200]))

    subsets = {s.data.label: s for s in dc.subset_groups[0].subsets}
    assert subsets['s2d'].to_mask().sum() > 0
    assert subsets['s2d (auto-ext)'].to_mask().sum() > 0
    with pytest.raises(IncompatibleAttribute):
        subsets[img.label].to_mask()


@pytest.mark.parametrize('image_first', [True, False])
def test_unrelated_subsets_not_in_data_menu(deconfigged_helper, mos_image, mos_spectrum2d,
                                            image_first):
    # A subset drawn on an image should not be listed in the data menu of the 2D spectrum
    # viewer (and vice versa) since the image and 2D spectrum pixel axes are not linked.
    loads = [(mos_image, 'Image', 'img'), (mos_spectrum2d, '2D Spectrum', 's2d')]
    for data, fmt, label in (loads if image_first else loads[::-1]):
        deconfigged_helper.load(data, format=fmt, data_label=label)

    img_viewer = deconfigged_helper.viewers['Image']
    s2d_viewer = deconfigged_helper.viewers['2D Spectrum']

    img_viewer._obj.glue_viewer.apply_roi(CircularROI(xc=50, yc=50, radius=10))
    s2d_viewer._obj.glue_viewer.apply_roi(RectangularROI(5, 50, 2, 8))

    img_choices = img_viewer.data_menu.layer.choices
    s2d_choices = s2d_viewer.data_menu.layer.choices
    assert 'Subset 1' in img_choices and 'Subset 2' not in img_choices
    assert 'Subset 2' in s2d_choices and 'Subset 1' not in s2d_choices
