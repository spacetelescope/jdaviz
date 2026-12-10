import numpy as np
import pytest
from astropy import coordinates as coord
from astropy import units as u
from astropy.modeling import models
from astropy.wcs import WCS
from astropy.wcs.utils import pixel_to_pixel
from glue.core import Data
from glue.core.roi import CircularROI
from glue.core.edit_subset_mode import NewMode
from glue.plugins.wcs_autolinking.wcs_autolinking import AffineLink
from gwcs import coordinate_frames as cf
from gwcs import WCS as GWCS
from numpy.testing import assert_allclose
from specutils import Spectrum

from jdaviz.configs.imviz.plugins.orientation.orientation import (
    base_wcs_layer_label, base_cube_wcs_layer_label, wcs_layer_label_for_ndim,
    CubeWCSLink, _cube_affine_link)
from jdaviz.configs.imviz.wcs_utils import get_compass_info, _get_rotated_nddata_from_label
from jdaviz.utils import get_spatial_wcs, get_spatial_shape


def _rotated_cube(shape=(3, 6, 8), rotation_deg=30, use_cd=False):
    # nz=3, ny=6, nx=8 with the celestial axes rotated on the sky
    flux = np.arange(np.prod(shape), dtype=float).reshape(shape) * u.Jy
    theta = np.deg2rad(rotation_deg)
    wcs_dict = {"CTYPE1": "RA---TAN", "CTYPE2": "DEC--TAN", "CTYPE3": "WAVE-LOG",
                "CRVAL1": 205, "CRVAL2": 27, "CRVAL3": 4.622e-7,
                "CRPIX1": 0, "CRPIX2": 0, "CRPIX3": 0, "PIXAR_SR": 10.,
                "TELESCOP": "JWST", "BUNIT": "Jy", "PIXAR_A2": 0.01}
    if use_cd:
        wcs_dict.update({"CD1_1": -0.0001 * np.cos(theta), "CD1_2": 0.0001 * np.sin(theta),
                         "CD2_1": 0.0001 * np.sin(theta), "CD2_2": 0.0001 * np.cos(theta),
                         "CD3_3": 8e-11})
    else:
        wcs_dict.update({"CDELT1": -0.0001, "CDELT2": 0.0001, "CDELT3": 8e-11,
                         "PC1_1": np.cos(theta), "PC1_2": -np.sin(theta),
                         "PC2_1": np.sin(theta), "PC2_2": np.cos(theta)})
    return Spectrum(flux=flux, wcs=WCS(wcs_dict), meta=wcs_dict)


def _gwcs_cube(shape=(5, 6, 8), rotation_deg=30, spectral_model=None):
    # JWST-like cube with a GWCS: (RA, Dec, wavelength in um), spectral axis first in the
    # array, celestial axes rotated on the sky and a bounding box
    nz, ny, nx = shape
    flux = np.arange(np.prod(shape), dtype=float).reshape(shape) * u.Jy
    celestial = (models.Shift(-3) & models.Shift(-2) | models.Rotation2D(rotation_deg) |
                 models.Scale(-1e-4) & models.Scale(1e-4) | models.Pix2Sky_TAN() |
                 models.RotateNative2Celestial(205, 27, 180))
    if spectral_model is None:
        spectral_model = models.Scale(8e-5) | models.Shift(4.62)
    pixel_frame = cf.CoordinateFrame(naxes=3, axes_type=('SPATIAL', 'SPATIAL', 'SPECTRAL'),
                                     axes_order=(0, 1, 2), unit=(u.pix, u.pix, u.pix),
                                     name='detector')
    world_frame = cf.CompositeFrame(
        [cf.CelestialFrame(reference_frame=coord.ICRS(), axes_order=(0, 1), unit=(u.deg, u.deg)),
         cf.SpectralFrame(axes_order=(2,), unit=(u.um,), axes_names=('wavelength',))],
        name='world')
    gw = GWCS([(pixel_frame, celestial & spectral_model), (world_frame, None)])
    gw.bounding_box = ((-0.5, nx - 0.5), (-0.5, ny - 0.5), (-0.5, nz - 0.5))
    return Spectrum(flux=flux, wcs=gw, spectral_axis_index=0)


def test_spatial_wcs_helpers(deconfigged_helper):
    deconfigged_helper.load(_rotated_cube(), format='3D Spectrum', data_label='cube')
    cube = deconfigged_helper._app.data_collection['cube']

    assert get_spatial_shape(cube) == (6, 8)
    spatial_wcs = get_spatial_wcs(cube.coords)
    assert spatial_wcs.naxis == 2
    assert spatial_wcs.has_celestial

    # 1D spectra have no spatial WCS
    assert get_spatial_wcs(deconfigged_helper._app.data_collection['cube (sum)'].coords) is None

    # the spatial WCS of a GWCS cube is a (cached) FITS approximation of its celestial axes
    gwcs_cube = _gwcs_cube()
    spatial_wcs = get_spatial_wcs(gwcs_cube.wcs)
    assert isinstance(spatial_wcs, WCS) and spatial_wcs.naxis == 2 and spatial_wcs.has_celestial
    assert get_spatial_wcs(gwcs_cube.wcs) is spatial_wcs
    sky_gwcs = gwcs_cube.wcs.pixel_to_world(3.2, 4.1, 0)[0]
    assert spatial_wcs.pixel_to_world(3.2, 4.1).separation(sky_gwcs).arcsec < 1e-3


@pytest.mark.parametrize('use_cd', [False, True])
def test_rotated_nddata_from_cube(deconfigged_helper, use_cd):
    deconfigged_helper.load(_rotated_cube(use_cd=use_cd), format='3D Spectrum',
                            data_label='cube')
    cube = deconfigged_helper._app.data_collection['cube']

    ndd = _get_rotated_nddata_from_label(deconfigged_helper._app, 'cube', 0 * u.deg)

    # the WCS-only layer is 3D, with the spectral axis in the same position as the cube
    assert ndd.data.shape == (3, 10, 10)
    assert ndd.meta['_WCS_ONLY'] is True
    assert ndd.meta['spectral_axis_index'] == 0
    assert isinstance(ndd.wcs, GWCS)
    assert ndd.wcs.pixel_n_dim == ndd.wcs.world_n_dim == 3
    assert ndd.wcs.world_axis_physical_types == ('pos.eq.ra', 'pos.eq.dec', 'em.wl')
    assert ndd.wcs.bounding_box is None  # the cube may extend beyond the placeholder array

    # the spectral axis is identical to that of the cube (including its WAVE-LOG sampling)
    assert_allclose(ndd.wcs.pixel_to_world_values(5, 5, [0, 1, 2])[2],
                    cube.coords.spectral.pixel_to_world_values([0, 1, 2]))
    assert np.isnan(ndd.wcs.pixel_to_world_values(5, 5, 3)[2])

    # the celestial axes are centered on the cube but distortion-free (no cross terms)
    spatial_wcs = get_spatial_wcs(ndd.wcs)
    degn = get_compass_info(spatial_wcs, (10, 10))[-3]
    assert_allclose(degn, 0, atol=1e-6)
    center = spatial_wcs.pixel_to_world(5, 5)
    cube_center = cube.coords.celestial.pixel_to_world(4, 3)
    assert center.separation(cube_center).arcsec < 1
    assert center.separation(ndd.wcs.pixel_to_world(5, 5, 0)[0]).arcsec < 1e-6


def test_cube_viewer_orientation(deconfigged_helper):
    deconfigged_helper.load(_rotated_cube(), format='3D Spectrum', data_label='cube')
    app = deconfigged_helper._app
    dc = app.data_collection
    viewer = deconfigged_helper.viewers['3D Spectrum']._obj.glue_viewer
    cube = dc['cube']
    cube_layer = [lyr for lyr in viewer.layers if lyr.layer.label == 'cube'][0]

    # the plugin is relevant for a cube viewer with spatial WCS
    plg = deconfigged_helper.plugins['Orientation']
    assert plg.viewer.choices == ['3D Spectrum']
    assert plg.align_by.selected == 'Pixels'
    assert deconfigged_helper.viewers['3D Spectrum'].data_menu._obj.orientation_enabled

    slice_plg = deconfigged_helper.plugins['Spectral Slice']
    slice_plg.value = viewer.slice_values[1]
    assert viewer.slice == 1

    plg.align_by = 'WCS'

    # a 3D default orientation layer is created and used as reference data
    assert base_cube_wcs_layer_label in dc.labels
    assert dc[base_cube_wcs_layer_label].ndim == 3
    assert viewer.state.reference_data.label == base_cube_wcs_layer_label
    assert viewer.state.linked_by_wcs is True
    assert plg.orientation.selected == base_cube_wcs_layer_label
    assert str(viewer.state.x_att) == 'Pixel Axis 2 [x]'
    assert str(viewer.state.y_att) == 'Pixel Axis 1 [y]'

    # the cube is WCS-linked (through an affine approximation by default) to the reference
    # layer while its spectral link to the extracted spectrum is preserved
    def _orientation_links():
        return [link for link in dc.external_links
                if base_cube_wcs_layer_label in (link.data1.label, link.data2.label)]
    wcs_links = _orientation_links()
    assert len(wcs_links) == 1
    assert isinstance(wcs_links[0], AffineLink)
    assert ({wcs_links[0].data1.label, wcs_links[0].data2.label} ==
            {base_cube_wcs_layer_label, 'cube'})
    assert any({getattr(link, 'data1', None), getattr(link, 'data2', None)} == {cube, dc['cube (sum)']}  # noqa
               for link in dc.external_links)

    # the cube still renders and the current slice is preserved
    assert viewer.slice == 1
    sliced = cube_layer.state.get_sliced_data()
    assert sliced.shape == (10, 10)
    assert np.nanmin(sliced) >= 3 * 6 * 8 / 3  # values from the second slice only
    assert np.all(np.isfinite([viewer.state.x_min, viewer.state.x_max,
                               viewer.state.y_min, viewer.state.y_max]))

    # WCS-only layers are hidden and not exposed in the data menu
    wcs_only_layer = [lyr for lyr in viewer.layers
                      if lyr.layer.label == base_cube_wcs_layer_label][0]
    assert wcs_only_layer.visible is False
    dm = deconfigged_helper.viewers['3D Spectrum'].data_menu
    assert base_cube_wcs_layer_label not in dm.layer.choices
    assert dm.orientation.choices == [base_cube_wcs_layer_label]

    # North-up East-left
    plg.set_north_up_east_left()
    assert viewer.state.reference_data.label == 'North-up, East-left (cube)'
    assert 'North-up, East-left' not in dc.labels
    assert viewer.slice == 1
    degn, _, flip = get_compass_info(get_spatial_wcs(viewer.state.reference_data.coords), (10, 10))[-3:]  # noqa
    assert_allclose(degn, 0, atol=1e-6)
    assert flip is False
    assert np.isnan(cube_layer.state.get_sliced_data()).any()  # rotated cube footprint

    # custom orientation
    plg.rotation_angle = 45
    plg.add_orientation(label='rot45')
    assert viewer.state.reference_data.label == 'rot45 (cube)'
    assert dc['rot45 (cube)'].ndim == 3

    # orientation can also be changed from the data menu
    dm.orientation = base_cube_wcs_layer_label
    assert viewer.state.reference_data.label == base_cube_wcs_layer_label
    assert dm.orientation.selected == base_cube_wcs_layer_label

    # mouseover coordinates are translated from the reference frame to the cube frame
    coords_info = app.session.application._tools['g-coords-info']
    coords_info._viewer_mouse_event(viewer, {'event': 'mousemove', 'domain': {'x': 5, 'y': 5}})
    info = coords_info.as_dict()
    x_cube, y_cube = info['pixel_x'], info['pixel_y']
    sky = cube.coords.celestial.pixel_to_world(x_cube, y_cube)
    assert_allclose((info['world_ra'], info['world_dec']), (sky.ra.deg, sky.dec.deg))
    assert_allclose(info['value'],
                    cube['flux'][viewer.slice, int(round(y_cube)), int(round(x_cube))])

    # a new cube viewer picks up the orientation layers
    app._on_new_viewer(__import__('jdaviz.core.events', fromlist=['NewViewerMessage']).NewViewerMessage(  # noqa
        viewer.__class__, data=None, sender=app), vid='cube2', name='cube2')
    deconfigged_helper.viewers['cube2'].data_menu.add_data('cube')
    viewer2 = app.get_viewer('cube2')
    assert viewer2.state.linked_by_wcs is True
    assert viewer2.state.reference_data.label == base_cube_wcs_layer_label

    # back to pixels: the cube is its own reference and the WCS links are removed
    plg.align_by = 'Pixels'
    assert viewer.state.reference_data.label == 'cube'
    assert viewer.state.linked_by_wcs is False
    assert len(_orientation_links()) == 0
    assert not any(isinstance(link, (CubeWCSLink, AffineLink)) for link in dc.external_links)
    assert viewer.slice == 1


def test_cube_viewer_orientation_gwcs(deconfigged_helper):
    """Cubes with a GWCS (e.g. JWST s3d products) can be aligned by WCS and rotated."""
    deconfigged_helper.load(_gwcs_cube(), format='3D Spectrum', data_label='cube')
    app = deconfigged_helper._app
    dc = app.data_collection
    cube = dc['cube']
    viewer = deconfigged_helper.viewers['3D Spectrum']._obj.glue_viewer
    cube_layer = [lyr for lyr in viewer.layers if lyr.layer.label == 'cube'][0]

    plg = deconfigged_helper.plugins['Orientation']
    assert plg._obj.wcs_linking_available
    slice_plg = deconfigged_helper.plugins['Spectral Slice']
    slice_plg.value = viewer.slice_values[2]

    plg.align_by = 'WCS'
    ref = dc[base_cube_wcs_layer_label]
    assert viewer.state.reference_data is ref
    assert viewer.state.linked_by_wcs is True
    assert viewer.slice == 2
    assert_allclose(ref.coords.pixel_to_world_values(5, 5, [0, 4])[2],
                    cube.coords.pixel_to_world_values(0, 0, [0, 4])[2])

    # evaluating a GWCS on every redraw is slow, so the cube is linked to its reference
    # layer through an (accurate) affine approximation by default
    def _ref_link():
        return [link for link in dc.external_links
                if {link.data1, link.data2} == {ref, cube}][0]
    link = _ref_link()
    assert isinstance(link, AffineLink)
    x, y, z = np.array([1., 4., 8.5]), np.array([2., 6., 9.]), np.array([0., 2., 4.])
    exact = np.array(pixel_to_pixel(ref.coords, cube.coords, x, y, z))
    inside = np.all(np.isfinite(exact), axis=0)  # the exact transform is NaN outside the cube
    assert inside.sum() == 2
    assert_allclose(np.array(link.forwards(x, y, z))[:, inside], exact[:, inside], atol=1e-6)
    sliced = cube_layer.state.get_sliced_data()
    assert np.nanmin(sliced) >= 2 * 6 * 8  # values from the third slice only

    plg.wcs_fast_approximation = False
    assert type(_ref_link()) is CubeWCSLink

    plg.set_north_up_east_left()
    assert viewer.state.reference_data.label == 'North-up, East-left (cube)'
    degn, _, flip = get_compass_info(get_spatial_wcs(viewer.state.reference_data.coords), (10, 10))[-3:]  # noqa
    assert_allclose(degn, 0, atol=1e-6)
    assert flip is False
    assert viewer.slice == 2
    assert np.isfinite(cube_layer.state.get_sliced_data()).any()

    # mouseover coordinates are translated from the reference frame to the cube frame
    coords_info = app.session.application._tools['g-coords-info']
    coords_info._viewer_mouse_event(viewer, {'event': 'mousemove', 'domain': {'x': 5, 'y': 5}})
    info = coords_info.as_dict()
    sky = cube.coords.pixel_to_world(info['pixel_x'], info['pixel_y'], 0)[0]
    assert_allclose((info['world_ra'], info['world_dec']), (sky.ra.deg, sky.dec.deg), atol=1e-6)


def test_cube_affine_link_fallback(deconfigged_helper):
    """The affine approximation is only used when it reproduces the WCS link to within a
    pixel; a cube whose spectral sampling differs non-linearly from the reference layer
    keeps the exact link."""
    deconfigged_helper.load(_gwcs_cube(), format='3D Spectrum', data_label='cube')
    plg = deconfigged_helper.plugins['Orientation']
    plg.align_by = 'WCS'
    ref = deconfigged_helper._app.data_collection[base_cube_wcs_layer_label]

    # same wavelength range as the reference layer, but sampled cubically
    nonlinear = models.Tabular1D(points=np.arange(5), lookup_table=4.62 + 3.2e-4 * (np.arange(5) / 4) ** 3,  # noqa
                                 bounds_error=False, fill_value=np.nan)
    other = _gwcs_cube(spectral_model=nonlinear)
    other_data = Data(label='other', coords=other.wcs, flux=other.flux.value)
    wcslink = CubeWCSLink(ref, other_data)
    with pytest.raises(Exception, match='affine approximation'):
        _cube_affine_link(wcslink)


def test_cube_subset_extraction_wcs_aligned(deconfigged_helper):
    deconfigged_helper.load(_rotated_cube(), format='3D Spectrum', data_label='cube')
    app = deconfigged_helper._app
    dc = app.data_collection
    viewer = deconfigged_helper.viewers['3D Spectrum']._obj.glue_viewer
    cube = dc['cube']

    plg = deconfigged_helper.plugins['Orientation']
    plg.align_by = 'WCS'

    # draw a spatial subset in the frame of the WCS-only reference layer
    app.session.edit_subset_mode.mode = NewMode
    viewer.apply_roi(CircularROI(xc=5, yc=5, radius=2))
    subset_group = dc.subset_groups[-1]
    assert subset_group.subset_state.xatt.parent.label == base_cube_wcs_layer_label

    # no subset layers are created on the WCS-only placeholder layers
    assert all(not lyr.layer.data.meta.get('_WCS_ONLY', False)
               for lyr in viewer.layers if 'Subset' in lyr.layer.label)

    # the region is translated into the pixel frame of the cube
    region = app.get_subsets(subset_group.label, spatial_only=True, wrt_data='cube')[0]['region']
    sky_region = app.get_subsets(subset_group.label, spatial_only=True,
                                 include_sky_region=True)[0]['sky_region']
    ref_center = get_spatial_wcs(dc[base_cube_wcs_layer_label].coords).pixel_to_world(5, 5)
    assert sky_region.center.separation(ref_center).arcsec < 1e-3
    expected_center = cube.coords.celestial.world_to_pixel(ref_center)
    assert_allclose((region.center.x, region.center.y), expected_center, atol=1e-6)

    # and the spectral extraction uses the glue mask of the cube
    se = deconfigged_helper.plugins['3D Spectral Extraction']
    se.aperture = subset_group.label
    extracted = se.extract(add_data=False)
    mask = cube.get_mask(subset_group.subset_state)
    assert mask.sum() > 0
    expected = np.array([cube['flux'][i][mask[i]].sum() for i in range(3)])
    assert_allclose(extracted.flux.value, expected)


def test_images_and_cubes_aligned_independently(deconfigged_helper):
    from astropy.nddata import NDData

    deconfigged_helper.load(_rotated_cube(), format='3D Spectrum', data_label='cube')
    plg = deconfigged_helper.plugins['Orientation']
    assert plg.viewer.choices == ['3D Spectrum']

    plg.align_by = 'WCS'
    dc = deconfigged_helper._app.data_collection
    assert base_cube_wcs_layer_label in dc.labels
    assert base_wcs_layer_label not in dc.labels
    cube_viewer = deconfigged_helper.viewers['3D Spectrum']._obj.glue_viewer
    assert cube_viewer.state.linked_by_wcs is True

    # loading an image while aligned by WCS creates the (2D) default orientation for image
    # viewers, without affecting the cube viewer
    image = NDData(np.ones((10, 10)), wcs=dc['cube'].coords.celestial, unit=u.Jy)
    deconfigged_helper.load(image, data_label='image', format='Image')
    image_viewer = deconfigged_helper.viewers['Image']._obj.glue_viewer
    assert plg.viewer.choices == ['3D Spectrum', 'Image']
    assert dc[base_wcs_layer_label].ndim == 2
    assert dc[base_cube_wcs_layer_label].ndim == 3
    assert image_viewer.state.linked_by_wcs is True
    assert image_viewer.state.reference_data.label == base_wcs_layer_label
    assert cube_viewer.state.linked_by_wcs is True
    assert cube_viewer.state.reference_data.label == base_cube_wcs_layer_label
    assert plg.align_by.selected == 'WCS'

    # each kind of viewer only exposes the orientation layers of its own dimensionality
    assert deconfigged_helper.viewers['Image'].data_menu.orientation.choices == [base_wcs_layer_label]  # noqa
    assert deconfigged_helper.viewers['3D Spectrum'].data_menu.orientation.choices == [base_cube_wcs_layer_label]  # noqa

    # the image is linked to the 2D reference and the cube to the 3D reference only
    # (images use the affine approximation of the WCS link by default)
    def _orientation_links():
        return [{link.data1.label, link.data2.label} for link in dc.external_links
                if hasattr(link, 'data1') and
                (link.data1.meta.get('_WCS_ONLY') or link.data2.meta.get('_WCS_ONLY'))]
    linked_pairs = _orientation_links()
    assert {base_wcs_layer_label, 'image[DATA]'} in linked_pairs
    assert {base_cube_wcs_layer_label, 'cube'} in linked_pairs
    assert len(linked_pairs) == 2

    # the image is still linked to the cube (by component type), independently of the
    # orientation layers
    def _image_cube_links():
        return [link for link in dc.external_links if hasattr(link, 'data1') and
                {link.data1.label, link.data2.label} == {'image[DATA]', 'cube'}]
    n_image_cube_links = len(_image_cube_links())
    assert n_image_cube_links > 0

    # orientations created from the plugin apply to the selected viewer kind only
    plg.viewer = 'Image'
    assert plg._obj.base_wcs_layer_label == base_wcs_layer_label
    plg.set_north_up_east_left()
    assert image_viewer.state.reference_data.label == 'North-up, East-left'
    assert cube_viewer.state.reference_data.label == base_cube_wcs_layer_label
    assert 'North-up, East-left (cube)' not in dc.labels

    plg.viewer = '3D Spectrum'
    assert plg._obj.base_wcs_layer_label == base_cube_wcs_layer_label
    assert plg.orientation.selected == base_cube_wcs_layer_label
    plg.set_north_up_east_left()
    assert cube_viewer.state.reference_data.label == 'North-up, East-left (cube)'
    assert image_viewer.state.reference_data.label == 'North-up, East-left'
    assert wcs_layer_label_for_ndim('North-up, East-left', 2) == 'North-up, East-left'

    # back to pixels: both kinds of viewers fall back to their own data
    plg.align_by = 'Pixels'
    assert image_viewer.state.linked_by_wcs is False
    assert image_viewer.state.reference_data.label == 'image[DATA]'
    assert cube_viewer.state.linked_by_wcs is False
    assert cube_viewer.state.reference_data.label == 'cube'
    assert len(_orientation_links()) == 0
    assert len(_image_cube_links()) == n_image_cube_links

    # and WCS alignment re-uses both existing default orientations
    plg.align_by = 'WCS'
    assert image_viewer.state.reference_data.label == base_wcs_layer_label
    assert cube_viewer.state.reference_data.label == base_cube_wcs_layer_label
    assert image_viewer.state.linked_by_wcs is True
    assert cube_viewer.state.linked_by_wcs is True
    assert len(_image_cube_links()) == n_image_cube_links
