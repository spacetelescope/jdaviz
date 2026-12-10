import warnings

from packaging.version import Version
import pytest

import numpy as np
from astropy import units as u
from astropy.io import fits
from astropy.nddata import NDData
from astropy.table import Table
from astropy.tests.helper import assert_quantity_allclose
from astropy.utils import minversion
from astropy.utils.data import get_pkg_data_filename
from glue.core.roi import CircularROI
from numpy.testing import assert_allclose, assert_array_equal
import photutils
from photutils.aperture import (ApertureStats, CircularAperture, EllipticalAperture,
                                RectangularAperture, EllipticalAnnulus)
from regions import (CircleAnnulusPixelRegion, CirclePixelRegion, CircleSkyRegion,
                     EllipsePixelRegion, RectanglePixelRegion, PixCoord)
from specutils import Spectrum

from jdaviz.configs.imviz.plugins.aper_phot_simple.aper_phot_plots import (
    _curve_of_growth, _radial_profile)
from jdaviz.configs.imviz.tests.utils import (BaseDeconfiggedImage_WCS_WCS,
                                              BaseImviz_WCS_NoWCS, make_4gaussians_image)
from jdaviz.core.custom_units_and_equivs import PIX2
from jdaviz.core.unit_conversion_utils import flux_unit_conversion


photutils.future_column_names = True
if minversion(photutils, '2.3.1.dev'):
    SEMIMAJOR_AXIS = 'semimajor_axis'
    SEMIMINOR_AXIS = 'semiminor_axis'
else:
    SEMIMAJOR_AXIS = 'semimajor_sigma'
    SEMIMINOR_AXIS = 'semiminor_sigma'


class TestSimpleAperPhot(BaseDeconfiggedImage_WCS_WCS):

    def test_plugin_wcs_dithered(self):
        self.orientation_plugin.align_by = 'WCS'

        reg = CirclePixelRegion(center=PixCoord(x=4.5, y=4.5), radius=4.5).to_sky(self.wcs_1)
        self.helper.plugins['Subset Tools'].import_region(reg)

        phot_plugin = self.helper.plugins['Aperture Photometry']

        # Model fitting is already tested in astropy.
        # Here, we enable it just to make sure it does not crash.
        phot_plugin.fit_radial_profile = True

        # Make sure invalid Data/Subset selection does not crash plugin.
        with pytest.raises(ValueError):
            phot_plugin.dataset.selected = 'no_such_data'
        with pytest.raises(ValueError):
            # will raise an error and revert to first entry
            phot_plugin.aperture.selected = 'no_such_subset'
        assert phot_plugin.aperture.selected == ''
        phot_plugin.aperture.selected = phot_plugin.aperture.labels[0]
        assert_allclose(phot_plugin.background_value, 0)

        phot_plugin.dataset.selected = 'has_wcs_1'
        phot_plugin.aperture.selected = phot_plugin.aperture.labels[0]
        with pytest.raises(ValueError):
            phot_plugin.background.selected = 'no_such_subset'
        assert phot_plugin.background.selected == 'Manual'
        assert_allclose(phot_plugin.background_value, 0)

        # Perform photometry on both images using same Subset.
        phot_plugin.dataset.selected = 'has_wcs_1'
        phot_plugin.aperture.selected = 'Subset 1'
        assert phot_plugin.dataset.selected_dc_item is not None
        phot_plugin._obj.vue_do_aper_phot()
        tbl = phot_plugin.export_table()
        assert len(tbl) == 1

        phot_plugin.dataset.selected = 'has_wcs_2'
        phot_plugin.current_plot_type = 'Radial Profile (Raw)'
        assert phot_plugin.dataset.selected_dc_item is not None
        assert phot_plugin.aperture.selected_spatial_region is not None
        assert phot_plugin.background.labels == ['Manual', 'Subset 1']
        assert_allclose(phot_plugin.background_value, 0)
        assert_allclose(phot_plugin.counts_factor, 0)
        assert_allclose(phot_plugin.pixel_area, 0)
        assert_allclose(phot_plugin.flux_scaling, 0)
        phot_plugin._obj.vue_do_aper_phot()
        tbl = phot_plugin.export_table()
        assert len(tbl) == 2
        assert phot_plugin._obj.plot_available
        assert len(phot_plugin.plot._obj.layers['profile'].layer.data['x']) > 0

        # Check photometry results.
        assert tbl.colnames == [
            'id', 'xcenter', 'ycenter', 'sky_center', 'background', 'sum',
            'sum_aper_area', 'pixarea_tot', 'aperture_sum_counts', 'aperture_sum_counts_err',
            'counts_fac', 'aperture_sum_mag', 'flux_scaling', 'min', 'max', 'mean', 'median',
            'mode', 'std', 'mad_std', 'var', 'biweight_location', 'biweight_midvariance',
            'fwhm', SEMIMAJOR_AXIS, SEMIMINOR_AXIS, 'orientation', 'eccentricity',
            'data_label', 'subset_label', 'timestamp']
        assert_array_equal(tbl['id'], [1, 2])
        assert_allclose(tbl['background'], 0)
        assert_quantity_allclose(tbl['sum_aper_area'], [63.617251, 62.22684693104279] * PIX2, rtol=1e-4)  # noqa
        assert_array_equal(tbl['pixarea_tot'], None)
        assert_array_equal(tbl['aperture_sum_counts'], None)
        assert_array_equal(tbl['aperture_sum_counts_err'], None)
        assert_array_equal(tbl['counts_fac'], None)
        assert_array_equal(tbl['aperture_sum_mag'], None)
        assert_array_equal(tbl['flux_scaling'], None)
        assert_allclose(tbl['min'], 1)
        assert_allclose(tbl['max'], 1)
        assert_allclose(tbl['mean'], 1)
        assert_allclose(tbl['median'], 1)
        assert_allclose(tbl['mode'], 1)
        assert_allclose(tbl['std'], 0)
        assert_allclose(tbl['mad_std'], 0)
        assert_allclose(tbl['var'], 0)
        assert_allclose(tbl['biweight_location'], 1)
        assert_allclose(tbl['biweight_midvariance'], 0)
        assert_quantity_allclose(tbl['fwhm'], 5.15018758 * u.pix)
        assert_quantity_allclose(tbl[SEMIMAJOR_AXIS], 2.18708329 * u.pix)
        assert_quantity_allclose(tbl[SEMIMINOR_AXIS], 2.18708329 * u.pix)
        assert_quantity_allclose(tbl['orientation'], 0 * u.deg)
        assert_quantity_allclose(tbl['eccentricity'], 0)
        assert_array_equal(tbl['data_label'], ['has_wcs_1', 'has_wcs_2'])
        assert_array_equal(tbl['subset_label'], ['Subset 1', 'Subset 1'])
        assert tbl['timestamp'].scale == 'utc'

        # Sky is the same but xcenter different due to dithering.
        # The aperture sum is different too because mask is a little off limit in second image.
        assert_quantity_allclose(tbl['xcenter'], [4.5, 5.5] * u.pix, rtol=1e-4)
        assert_quantity_allclose(tbl['ycenter'], 4.5 * u.pix, rtol=1e-4)
        sky = tbl['sky_center']
        assert_allclose(sky.ra.deg, 337.518943)
        assert_allclose(sky.dec.deg, -20.832083)
        assert_allclose(tbl['sum'], [63.617251, 62.22684693104279], rtol=1e-4)

        # Make sure it also works on an ellipse subset.
        reg = EllipsePixelRegion(center=PixCoord(x=4.5, y=2.0), width=9.0, height=4.0).to_sky(self.wcs_1)  # noqa: E501
        self.helper.plugins['Subset Tools'].combination_mode = 'new'
        self.helper.plugins['Subset Tools'].import_region(reg)

        phot_plugin.dataset.selected = 'has_wcs_1'
        phot_plugin.aperture.selected = 'Subset 2'
        phot_plugin.current_plot_type = 'Radial Profile'
        phot_plugin._obj.vue_do_aper_phot()
        tbl = phot_plugin.export_table()
        assert len(tbl) == 3  # New result is appended
        assert tbl[-1]['id'] == 3
        assert_quantity_allclose(tbl[-1]['xcenter'], 4.5 * u.pix, rtol=1e-4)
        assert_quantity_allclose(tbl[-1]['ycenter'], 2 * u.pix, rtol=1e-4)
        sky = tbl[-1]['sky_center']
        assert_allclose(sky.ra.deg, 337.51894336144454, rtol=1e-4)
        assert_allclose(sky.dec.deg, -20.832777499255897, rtol=1e-4)
        assert_quantity_allclose(tbl[-1]['sum_aper_area'], 28.274334 * PIX2, rtol=1e-4)
        assert_allclose(tbl[-1]['sum'], 28.274334, rtol=1e-4)
        assert_allclose(tbl[-1]['mean'], 1, rtol=1e-4)
        assert tbl[-1]['data_label'] == 'has_wcs_1'
        assert tbl[-1]['subset_label'] == 'Subset 2'

        # Make sure it also works on a rectangle subset.
        # We also subtract off background from itself here.
        reg = RectanglePixelRegion(center=PixCoord(x=4.5, y=4.5), width=9, height=9).to_sky(self.wcs_1)  # noqa: E501
        self.helper.plugins['Subset Tools'].combination_mode = 'new'
        self.helper.plugins['Subset Tools'].import_region(reg)

        phot_plugin.dataset.selected = 'has_wcs_1'
        phot_plugin.aperture.selected = 'Subset 3'
        phot_plugin.background.selected = 'Subset 3'
        assert_allclose(phot_plugin.background_value, 1)
        phot_plugin._obj.vue_do_aper_phot()
        tbl = phot_plugin.export_table()
        assert len(tbl) == 4  # New result is appended
        assert tbl[-1]['id'] == 4
        assert_quantity_allclose(tbl[-1]['xcenter'], 4.5 * u.pix)
        assert_quantity_allclose(tbl[-1]['ycenter'], 4.5 * u.pix)
        sky = tbl[-1]['sky_center']
        assert_allclose(sky.ra.deg, 337.51894336144454, rtol=1e-4)
        assert_allclose(sky.dec.deg, -20.832083, rtol=1e-4)
        assert_quantity_allclose(tbl[-1]['sum_aper_area'], 81 * PIX2)
        assert_allclose(tbl[-1]['sum'], 0)
        assert_allclose(tbl[-1]['mean'], 0)
        assert tbl[-1]['data_label'] == 'has_wcs_1'
        assert tbl[-1]['subset_label'] == 'Subset 3'

        # Make sure background auto-updates.
        phot_plugin.background.selected = 'Manual'
        assert_allclose(phot_plugin.background_value, 1)  # Keeps last value
        phot_plugin.background.selected = 'Subset 1'
        assert_allclose(phot_plugin.background_value, 1)

        hdu3 = fits.ImageHDU(np.ones((10, 10)) + 1, name='SCI')
        hdu3.header.update(self.wcs_2.to_header())
        self.helper.load(hdu3, format='Image', data_label='twos')
        phot_plugin.dataset.selected = 'twos'
        assert_allclose(phot_plugin.background_value, 2)  # Recalculate based on new Data

        # Curve of growth
        phot_plugin.current_plot_type = 'Curve of Growth'
        phot_plugin._obj.vue_do_aper_phot()
        assert phot_plugin.plot._obj.figure.title == 'Curve of growth from aperture center'

    def test_batch_unpack(self):
        phot_plugin = self.helper.plugins['Aperture Photometry']

        # NOTE: these input values are not currently validated, so it does not matter that the
        # datasets and subsets do not exist with these names (if that changes, this test will
        # need to be udpated accordingly)
        unpacked = phot_plugin.unpack_batch_options(dataset=['image1', 'image2'],
                                                    aperture=['Subset 1', 'Subset 2'],
                                                    background=['Subset 3'],
                                                    flux_scaling=3)
        assert unpacked == [{'aperture': 'Subset 1',
                             'dataset': 'image1',
                             'background': 'Subset 3',
                             'flux_scaling': 3},
                            {'aperture': 'Subset 2',
                             'dataset': 'image1',
                             'background': 'Subset 3',
                             'flux_scaling': 3},
                            {'aperture': 'Subset 1',
                             'dataset': 'image2',
                             'background': 'Subset 3',
                             'flux_scaling': 3},
                            {'aperture': 'Subset 2',
                             'dataset': 'image2',
                             'background': 'Subset 3',
                             'flux_scaling': 3}]

    def test_batch_phot(self):

        self.orientation_plugin.align_by = 'WCS'
        self.subset_plugin.import_region(
            CirclePixelRegion(center=PixCoord(x=4.5, y=4.5), radius=4.5)
        )  # Draw a circle

        phot_plugin = self.helper.plugins['Aperture Photometry']
        assert phot_plugin.dataset.choices == ['has_wcs_1', 'has_wcs_2']
        assert phot_plugin.aperture.choices == ['Subset 1']

        phot_plugin.aperture.selected = 'Subset 1'
        phot_plugin.calculate_batch_photometry([{'dataset': 'has_wcs_1', 'aperture': 'Subset 1'},  # noqa
                                                {'dataset': 'has_wcs_2'}])

        assert len(phot_plugin.table._obj) == 2

        with pytest.raises(RuntimeError):
            phot_plugin.calculate_batch_photometry([{'dataset': 'has_wcs_1', 'aperture': 'DNE'},  # noqa
                                                    {'dataset': 'has_wcs_2', 'aperture': 'Subset 1'}])  # noqa

        # second entry above should have been successful, resulting in one addition to the results
        assert len(phot_plugin.table._obj) == 3

        # now run through the UI directly
        phot_plugin.multiselect = True
        phot_plugin.dataset.select_all()
        phot_plugin.aperture.select_none()
        assert len(phot_plugin.unpack_batch_options()) == 0
        phot_plugin._obj.vue_do_aper_phot()

        assert len(phot_plugin.table._obj) == 3
        phot_plugin.aperture.select_all()
        assert len(phot_plugin.unpack_batch_options()) == 2
        phot_plugin._obj.vue_do_aper_phot()
        assert len(phot_plugin.table._obj) == 5


class TestSimpleAperPhot_NoWCS(BaseImviz_WCS_NoWCS):
    def test_plugin_no_wcs(self):
        # Most things already tested above, so not re-tested here.
        self.imviz.plugins['Subset Tools'].import_region(
            CirclePixelRegion(center=PixCoord(x=4.5, y=4.5), radius=4.5)
        )  # Draw a circle
        phot_plugin = self.imviz.plugins['Aperture Photometry']

        phot_plugin.dataset.selected = 'has_wcs[SCI,1]'
        phot_plugin.aperture.selected = 'Subset 1'
        phot_plugin._obj.vue_do_aper_phot()
        tbl = phot_plugin.export_table()
        assert len(tbl) == 1

        phot_plugin.dataset.selected = 'no_wcs[SCI,1]'
        phot_plugin._obj.vue_do_aper_phot()
        tbl = phot_plugin.export_table()
        assert len(tbl) == 1  # Old table discarded due to incompatible column
        assert_array_equal(tbl['sky_center'], None)


class TestAdvancedAperPhot:
    @pytest.fixture(autouse=True)
    def setup_class(self, deconfigged_helper):
        # Reference image
        fn_1 = get_pkg_data_filename('data/gauss100_fits_wcs.fits')
        deconfigged_helper.load(fn_1, format='Image')
        # Different pixel scale
        deconfigged_helper.load(get_pkg_data_filename('data/gauss100_fits_wcs_block_reduced.fits'),
                                format='Image')
        # Different pixel scale + rotated
        deconfigged_helper.load(get_pkg_data_filename('data/gauss100_fits_wcs_block_reduced_rotated.fits'),  # noqa: E501
                                format='Image')

        # Link them by WCS
        deconfigged_helper.plugins['Orientation'].align_by = 'WCS'
        w = deconfigged_helper._app.data_collection[0].coords

        # Regions to be used for aperture photometry
        deconfigged_helper.plugins['Subset Tools'].import_region([
            CirclePixelRegion(center=PixCoord(x=145.1, y=168.3), radius=5).to_sky(w),
            CirclePixelRegion(center=PixCoord(x=48.3, y=200.3), radius=5).to_sky(w),
            EllipsePixelRegion(center=PixCoord(x=84.7, y=224.1), width=23, height=9, angle=2.356 * u.rad).to_sky(w),  # noqa: E501
            RectanglePixelRegion(center=PixCoord(x=229, y=152), width=17, height=7).to_sky(w)],
            combination_mode='new')

        self.imviz = deconfigged_helper
        self.viewer = deconfigged_helper.viewers['Image']._obj.glue_viewer
        self.phot_plugin = deconfigged_helper.plugins["Aperture Photometry"]

    @pytest.mark.parametrize(('data_label', 'local_bkg'), [
        ('gauss100_fits_wcs[PRIMARY,1]', 5.0),
        ('gauss100_fits_wcs_block_reduced[PRIMARY,1]', 20.0),
        ('gauss100_fits_wcs_block_reduced_rotated[PRIMARY,1]', 20.0)])
    @pytest.mark.parametrize(('subset_label', 'expected_sum'), [
        ('Subset 1', 738.8803424408962),
        ('Subset 2', 857.5194857987592),
        ('Subset 3', 472.17364321556005),
        ('Subset 4', 837.0023608207703)])
    def test_aperphot(self, data_label, local_bkg, subset_label, expected_sum):
        """All data should give similar result for the same Subset."""
        self.phot_plugin.dataset.selected = data_label
        self.phot_plugin.aperture.selected = subset_label
        self.phot_plugin.background.selected = 'Manual'
        self.phot_plugin.background_value = local_bkg
        self.phot_plugin._obj.vue_do_aper_phot()
        tbl = self.phot_plugin.export_table()

        # Imperfect down-sampling and imperfect apertures, so 10% is good enough.
        assert_allclose(tbl['sum'][-1], expected_sum, rtol=0.1)

    @pytest.mark.parametrize(('data_label', 'fac'), [
        ('gauss100_fits_wcs[PRIMARY,1]', 1),
        ('gauss100_fits_wcs_block_reduced[PRIMARY,1]', 4),
        ('gauss100_fits_wcs_block_reduced_rotated[PRIMARY,1]', 4)
    ])
    @pytest.mark.parametrize(('bg_label', 'expected_bg'), [
        ('Subset 2', 12.269274711608887),
        ('Subset 3', 7.935906410217285),
        ('Subset 4', 11.120951652526855)])
    def test_sky_background(self, data_label, fac, bg_label, expected_bg):
        """All background (median) should give similar result for the same Subset.
        Down-sampled data has higher factor due to flux conservation.
        """
        self.phot_plugin.dataset.selected = data_label
        self.phot_plugin.aperture.selected = "Subset 1"  # Does not matter
        self.phot_plugin.background.selected = bg_label

        # Imperfect down-sampling and abusing apertures, so 10% is good enough.
        assert_allclose(float(self.phot_plugin.background_value), expected_bg * fac, rtol=0.1)


def test_annulus_background(deconfigged_helper):
    gauss4 = make_4gaussians_image()  # The background has a mean of 5 with noise
    ones = np.ones(gauss4.shape)
    bg_4gauss_1 = 5.802287
    bg_4gauss_2 = 5.052332
    bg_4gauss_3 = 45.416834
    bg_4gauss_4 = 4.939397

    deconfigged_helper.load(gauss4, data_label='four_gaussians', format='Image')
    deconfigged_helper.load(ones, data_label='ones', format='Image')

    phot_plugin = deconfigged_helper.plugins['Aperture Photometry']
    phot_plugin.dataset.selected = 'ones'

    # Mark an object of interest
    circle_1 = CirclePixelRegion(center=PixCoord(x=150, y=25), radius=7)
    # Load annulus (this used to be part of the plugin but no longer)
    annulus_1 = CircleAnnulusPixelRegion(
        PixCoord(x=150, y=25), inner_radius=7, outer_radius=17)
    deconfigged_helper.plugins['Subset Tools'].import_region([circle_1, annulus_1],
                                                             combination_mode='new')

    phot_plugin.aperture.selected = 'Subset 1'
    phot_plugin.background.selected = 'Subset 2'

    # Check annulus for ones
    assert_allclose(phot_plugin.background_value, 1)

    # Switch data
    phot_plugin.dataset.selected = 'four_gaussians'
    assert_allclose(phot_plugin.background_value, bg_4gauss_1)  # Changed

    # Draw ellipse on another object
    ellipse_1 = EllipsePixelRegion(center=PixCoord(x=20.5, y=37.5), width=41, height=15)
    # Load annulus (this used to be part of the plugin but no longer)
    annulus_2 = CircleAnnulusPixelRegion(
        PixCoord(x=20.5, y=37.5), inner_radius=20.5, outer_radius=30.5)
    deconfigged_helper.plugins['Subset Tools'].import_region([ellipse_1, annulus_2],
                                                             combination_mode='new')

    # Subset 4 (annulus) should be available in both sets of choices, but invalid for selection as
    # aperture
    assert 'Subset 4' in phot_plugin.aperture.choices
    assert 'Subset 4' in phot_plugin.background.choices

    phot_plugin.aperture.selected = 'Subset 4'
    assert not phot_plugin.aperture.selected_validity.get('is_aperture', True)
    with pytest.raises(ValueError, match="Selected aperture is not valid"):
        phot_plugin.calculate_photometry()

    phot_plugin.aperture.selected = 'Subset 3'
    assert phot_plugin.aperture.selected_validity.get('is_aperture', False)
    phot_plugin.background.selected = 'Subset 4'

    # Check new annulus for four_gaussians
    assert_allclose(phot_plugin.background_value, bg_4gauss_2)  # Changed

    # Switch to manual, should not change
    phot_plugin.background.selected = 'Manual'
    assert_allclose(phot_plugin.background_value, bg_4gauss_2)

    # Switch to Subset, should change a lot because this is not background area
    phot_plugin.background.selected = 'Subset 1'
    assert_allclose(phot_plugin.background_value, bg_4gauss_3)

    # Switch back to annulus, should be same as before in same mode
    phot_plugin.background.selected = 'Subset 4'
    assert_allclose(phot_plugin.background_value, bg_4gauss_2)

    # Edit the annulus and make sure background updates
    subset_plugin = deconfigged_helper.plugins['Subset Tools']._obj
    subset_plugin.subset_selected = "Subset 4"
    subset_plugin._set_value_in_subset_definition(0, "X Center (pixels)", "value", 25.5)
    subset_plugin._set_value_in_subset_definition(0, "Y Center (pixels)", "value", 42.5)
    subset_plugin._set_value_in_subset_definition(0, "Inner Radius (pixels)", "value", 40)
    subset_plugin._set_value_in_subset_definition(0, "Outer Radius (pixels)", "value", 45)
    subset_plugin.vue_update_subset()
    assert_allclose(phot_plugin.background_value, bg_4gauss_4)


def test_fit_radial_profile_with_nan(deconfigged_helper):
    gauss4 = make_4gaussians_image()  # The background has a mean of 5 with noise
    # Insert NaN
    gauss4[25, 150] = np.nan

    deconfigged_helper.load(gauss4, data_label='four_gaussians', format='Image')

    # Mark an object of interest
    circle_1 = CirclePixelRegion(center=PixCoord(x=150, y=25), radius=7)
    deconfigged_helper.plugins['Subset Tools'].import_region(
        [circle_1], combination_mode='new')

    phot_plugin = deconfigged_helper.plugins['Aperture Photometry']
    phot_plugin.dataset.selected = 'four_gaussians'
    phot_plugin.aperture.selected = 'Subset 1'
    phot_plugin.current_plot_type = 'Radial Profile'
    phot_plugin.fit_radial_profile = True
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # Fitter warnings do not matter, only want error.
        phot_plugin._obj.vue_do_aper_phot()
    tbl = deconfigged_helper.plugins['Aperture Photometry'].export_table()

    assert phot_plugin._obj.result_failed_msg == ''
    assert_allclose(tbl['sum'][0], 8590.419296)


# NOTE: Extracting the cutout for radial profile is aperture
#       shape agnostic, so we use ellipse as representative case.
# NOTE: This test only tests the radial profile algorithm and does
#       not care if the actual plugin use centroid or not.
class TestRadialProfile():
    def setup_class(self):
        data = np.ones((51, 51)) * u.nJy
        aperture = EllipticalAperture((25, 25), 20, 15)
        phot_aperstats = ApertureStats(data, aperture)
        self.data = data
        self.bbox = phot_aperstats.bbox
        self.centroid = phot_aperstats.centroid

    def test_profile_raw(self):
        x_arr, y_arr = _radial_profile(self.data, self.bbox, self.centroid, raw=True)

        # TODO: min pin next photutils release (probably 3.0.1) and remove this conditional check
        if Version(photutils.__version__) > Version('3.0.0'):
            # Too many data points to compare each one for X.
            assert x_arr.shape == y_arr.shape == (1373, )
        else:
            assert x_arr.shape == y_arr.shape == (1371,)

        assert_allclose(x_arr.min(), 0)
        assert_allclose(x_arr.max(), 21)
        assert_allclose(y_arr, 1)

    def test_profile_imexam(self):
        x_arr, y_arr = _radial_profile(self.data, self.bbox, self.centroid, raw=False)
        assert_allclose(x_arr, np.arange(21) + 0.5)
        assert_allclose(y_arr, 1)


# NOTE: This test only tests the curve of growth algorithm and does
#       not care if the actual plugin use centroid or not
@pytest.mark.parametrize('with_unit', (False, True))
def test_curve_of_growth(with_unit):
    data = np.ones((51, 51))
    cen = (25, 25)
    if with_unit:
        data = data << (u.MJy / u.sr)
        data_unit = data.unit.to_string()
        bg = 0 * data.unit
        pixarea_fac = 1 * u.sr
        expected_ylabel = 'MJy'
    else:
        data_unit = None
        bg = 0
        pixarea_fac = None
        expected_ylabel = 'Value'

    apertures = (CircularAperture(cen, 20),
                 EllipticalAperture(cen, 20, 15),
                 RectangularAperture(cen, 40, 30))

    for aperture in apertures:
        astat = ApertureStats(data, aperture)
        x_arr, sum_arr, x_label, y_label = _curve_of_growth(
            data, astat.centroid, aperture, background=bg, pixarea_fac=pixarea_fac,
            image_unit=data_unit)
        assert_allclose(x_arr, [2, 4, 6, 8, 10, 12, 14, 16, 18, 20])
        assert y_label == expected_ylabel
        assert x_label == 'Radius (pix)'
        assert_allclose(sum_arr, [
            12.566371, 50.265482, 113.097336, 201.06193, 314.159265,
            452.389342, 615.75216, 804.247719, 1017.87602, 1256.637061])

    with pytest.raises(TypeError, match='Unsupported aperture'):
        _curve_of_growth(data, cen, EllipticalAnnulus(cen, 3, 8, 5), pixarea_fac=pixarea_fac)


def test_cubeviz_batch(deconfigged_helper, spectrum1d_cube_fluxunit_jy_per_steradian, image_nddata_wcs_sb):  # noqa
    # First load an image so we can check that this works with mixed data
    deconfigged_helper.load(image_nddata_wcs_sb, data_label='image', format='Image')
    deconfigged_helper.load(spectrum1d_cube_fluxunit_jy_per_steradian, data_label='cube')
    phot_plugin = deconfigged_helper.plugins['Aperture Photometry']
    uc_plugin = deconfigged_helper.plugins['Unit Conversion']
    subset_plugin = deconfigged_helper.plugins['Subset Tools']

    subset_plugin.import_region(CirclePixelRegion(center=PixCoord(x=5, y=5), radius=2),
                                combination_mode='new')
    subset_plugin.import_region(CirclePixelRegion(center=PixCoord(x=3, y=3), radius=2),
                                combination_mode='new')

    phot_plugin.dataset.selected = 'cube'
    phot_plugin.multiselect = True
    phot_plugin.aperture.selected = ['Subset 1', 'Subset 2']

    phot_plugin.calculate_batch_photometry(full_exceptions=True)
    assert len(phot_plugin.table._obj) == 2
    tbl = deconfigged_helper.plugins['Aperture Photometry'].export_table()
    assert_quantity_allclose(tbl['sum'], [5.980836e-12, 2.037396e-10] * u.Jy, rtol=1e-4)

    # Test that it still works after unit conversion
    uc_plugin.flux_unit = 'MJy'

    phot_plugin.calculate_batch_photometry(full_exceptions=True)

    assert len(phot_plugin.table._obj) == 4
    tbl = deconfigged_helper.plugins['Aperture Photometry'].export_table()
    # get_aperture_photometry_results converts all to the same units
    assert_quantity_allclose(tbl['sum'],
                             [5.980836e-12, 2.037396e-10, 5.980836e-12, 2.037396e-10] * u.Jy,
                             rtol=1e-4)


def test_cube_aperphot_with_images_aligned_by_wcs(deconfigged_helper, image_nddata_wcs_sb,
                                                  spectrum1d_cube_fluxunit_jy_per_steradian):
    """
    Cubes are WCS-linked to their own (3D) default orientation layer, so a subset drawn
    on a cube while aligned by WCS is parented to that layer and returned as a SkyRegion,
    which aperture photometry on the cube must translate back into the cube pixel frame.
    """
    from regions import CircleSkyRegion
    from jdaviz.configs.imviz.plugins.orientation.orientation import base_cube_wcs_layer_label
    from jdaviz.utils import get_spatial_wcs

    deconfigged_helper.load(image_nddata_wcs_sb, data_label='image', format='Image')
    deconfigged_helper.plugins['Orientation'].align_by = 'WCS'
    deconfigged_helper.load(spectrum1d_cube_fluxunit_jy_per_steradian,
                            data_label='cube', format='3D Spectrum')

    dc = deconfigged_helper._app.data_collection
    cube_viewer = deconfigged_helper.viewers['3D Spectrum']._obj.glue_viewer
    assert cube_viewer.state.reference_data.label == base_cube_wcs_layer_label

    # draw the aperture centered on cube pixel (2, 1.5) with a radius of 1.5 cube pixels,
    # expressed in the pixel frame of the reference layer
    cube_wcs = get_spatial_wcs(dc['cube'].coords)
    ref_wcs = get_spatial_wcs(dc[base_cube_wcs_layer_label].coords)
    xc, yc = ref_wcs.world_to_pixel(cube_wcs.pixel_to_world(2, 1.5))
    x_edge, _ = ref_wcs.world_to_pixel(cube_wcs.pixel_to_world(3.5, 1.5))
    cube_viewer.apply_roi(CircularROI(float(xc), float(yc), abs(float(x_edge - xc))))

    subset_state = dc.subset_groups[0].subset_state
    assert subset_state.attributes[0].parent.label == base_cube_wcs_layer_label

    phot_plugin = deconfigged_helper.plugins['Aperture Photometry']
    phot_plugin.dataset.selected = 'cube'
    phot_plugin.aperture.selected = 'Subset 1'
    assert isinstance(phot_plugin.aperture.selected_spatial_region, CircleSkyRegion)

    phot_plugin.calculate_photometry()
    tbl = phot_plugin.export_table()
    assert_quantity_allclose(tbl['sum'][-1], 1.819266e-10 * u.Jy, rtol=1e-3)


def test_image_aperphot_with_subset_drawn_on_cube(deconfigged_helper,
                                                  spectrum1d_cube_fluxunit_jy_per_steradian):
    """
    A subset drawn on a cube has pixel coordinates in the cube's frame, so when used on an
    image (or in an image viewer) while aligned by WCS, it must be translated through the sky.
    """
    cube = spectrum1d_cube_fluxunit_jy_per_steradian
    # image on the same sky as the cube, but with its pixel grid offset
    wcs = cube.wcs.celestial
    wcs.wcs.crpix += [10, 20]
    img = NDData(np.arange(3600.).reshape(60, 60) * u.Jy / u.sr, wcs=wcs)

    deconfigged_helper.load(img, data_label='image', format='Image', align_by='WCS')
    image_viewer = deconfigged_helper.viewers['Image']._obj.glue_viewer

    deconfigged_helper.load(cube, data_label='cube', format='3D Spectrum')
    cube_viewer = deconfigged_helper.viewers['3D Spectrum']._obj.glue_viewer
    cube_viewer.apply_roi(CircularROI(2, 1.5, 1))

    assert deconfigged_helper.plugins['Orientation'].align_by == 'WCS'

    phot_plugin = deconfigged_helper.plugins['Aperture Photometry']
    phot_plugin.dataset.selected = 'image[DATA]'
    phot_plugin.aperture.selected = 'Subset 1'
    phot_plugin.background.selected = 'Subset 1'
    sky_region = phot_plugin.aperture.selected_spatial_region
    assert isinstance(sky_region, CircleSkyRegion)

    # aperture overlay in the image viewer is drawn in the frame of its reference layer
    # check center coords
    x, y, _ = phot_plugin.aperture._get_mark_coords_and_validate(image_viewer)
    ref_center = sky_region.to_pixel(image_viewer.state.reference_data.coords).center
    assert_allclose((np.nanmean(x), np.nanmean(y)), (ref_center.x, ref_center.y), atol=0.1)

    # and background
    expected = sky_region.to_pixel(wcs)
    assert_allclose(phot_plugin.background_value,
                    np.nanmedian(expected.to_mask(mode='center').get_values(img.data)))

    phot_plugin.calculate_photometry()
    tbl = phot_plugin.export_table()
    assert_allclose((tbl['xcenter'][-1].value, tbl['ycenter'][-1].value),
                    (expected.center.x, expected.center.y))


@pytest.mark.parametrize('helper_name', ['imviz_helper', 'deconfigged_helper'])
def test_aper_phot_basic(helper_name, image_2d_wcs, request):
    """
    Test that the most basic aperture photometry workflow (loading an image,
    creating one subset, and clicking the button) works in both imviz and
    deconfigged.
    """

    helper = request.getfixturevalue(helper_name)

    data = NDData(np.ones((10, 10)), wcs=image_2d_wcs)
    helper.load(data)

    # Create and import aperture
    reg = CirclePixelRegion(center=PixCoord(x=4.5, y=4.5), radius=4.5)
    helper.plugins['Subset Tools'].import_region(reg)

    phot_plugin = helper.plugins['Aperture Photometry']
    phot_plugin.aperture.selected = 'Subset 1'
    phot_plugin.calculate_photometry()

    tbl = phot_plugin.export_table()
    assert len(tbl) == 1


@pytest.mark.parametrize('load_order', [('surface_brightness', 'counts'),
                                        ('counts', 'surface_brightness')])
@pytest.mark.parametrize('plot_type', ['Curve of Growth', 'Radial Profile', 'Radial Profile (Raw)'])
@pytest.mark.parametrize('image_units', [(u.Jy / u.sr, u.count), (u.Jy, u.count / u.sr)])
@pytest.mark.parametrize('helper_name', ['imviz_helper', 'deconfigged_helper'])
def test_aper_phot_mixed_units(helper_name, image_2d_wcs, load_order, plot_type, image_units,
                               request):
    """Mixed-unit photometry must retain each dataset's applicable units.

    In imviz (no Unit Conversion plugin), display units always resolve to
    the native data units. In deconfigged, datasets that cannot be converted
    to the global display units (e.g. counts) retain their native units.
    """
    helper = request.getfixturevalue(helper_name)
    images = {
        'surface_brightness': NDData(np.full((10, 10), 10.0),
                                     wcs=image_2d_wcs, unit=image_units[0]),
        'counts': NDData(np.full((10, 10), 20.0), wcs=image_2d_wcs, unit=image_units[1]),
    }
    for label in load_order:
        helper.load(images[label], data_label=label, format='Image')

    aperture = RectanglePixelRegion(center=PixCoord(x=5, y=5), width=2, height=2)
    helper.plugins['Subset Tools'].import_region(aperture)
    phot_plugin = helper.plugins['Aperture Photometry']
    phot_plugin.aperture.selected = 'Subset 1'
    phot_plugin.background.selected = 'Manual'
    phot_plugin.current_plot_type = plot_type

    for label in load_order:
        phot_plugin.dataset.selected = f'{label}[DATA]'
        native_unit = images[label].unit
        assert u.Unit(phot_plugin._obj.display_unit) == native_unit
        solid_angle = u.sr if native_unit in (u.Jy / u.sr, u.count / u.sr) else None
        assert phot_plugin._obj.display_solid_angle_unit == ('sr' if solid_angle else '')
        assert u.Unit(phot_plugin._obj.flux_scaling_display_unit) == (
            native_unit * (solid_angle or u.dimensionless_unscaled))
        phot_plugin.background_value = 0
        phot_plugin.pixel_area = 1
        result, _ = phot_plugin.calculate_photometry()
        expected_sum = 4 * images[label].data[0, 0] * native_unit
        if solid_angle:
            expected_sum *= (1 * u.arcsec**2).to(u.sr)

        assert len(result) == 1
        assert result['data_label'][0] == f'{label}[DATA]'
        assert result['subset_label'][0] == 'Subset 1'
        assert_quantity_allclose(result['sum'][0], expected_sum)
        assert_quantity_allclose(result['sum_aper_area'][0], 4 * PIX2)
        assert_quantity_allclose(result['mean'][0], images[label].data[0, 0] * images[label].unit)
        assert_quantity_allclose(result['var'][0], 0 * images[label].unit**2)
        if plot_type == 'Curve of Growth':
            assert u.Unit(phot_plugin.plot._obj.figure.axes[1].label) == expected_sum.unit


def test_aper_phot_mixed_units_with_spectrum(deconfigged_helper, image_2d_wcs):
    """
    Mixed viewer types: images (image viewer) and a 1D spectrum (spectrum
    viewer) share the app-wide display units. Changing the global flux unit
    should convert photometry of convertible datasets while counts data
    retains its native units.
    """
    deconfigged_helper.load(NDData(np.ones((10, 10)), wcs=image_2d_wcs, unit=u.MJy / u.sr),
                            data_label='sb', format='Image')
    deconfigged_helper.load(NDData(np.full((10, 10), 2.0), wcs=image_2d_wcs, unit=u.count),
                            data_label='ct', format='Image')
    spec = Spectrum(spectral_axis=np.linspace(1, 2, 10) * u.um, flux=np.ones(10) * u.Jy)
    deconfigged_helper.load(spec, format='1D Spectrum', data_label='spec')

    uc = deconfigged_helper.plugins['Unit Conversion']
    assert uc.flux_unit.selected == 'MJy'
    assert uc.angle_unit.selected == 'sr'

    deconfigged_helper.plugins['Subset Tools'].import_region(
        RectanglePixelRegion(center=PixCoord(x=5, y=5), width=2, height=2))
    phot_plugin = deconfigged_helper.plugins['Aperture Photometry']
    phot_plugin.aperture.selected = 'Subset 1'
    phot_plugin.background.selected = 'Manual'

    # surface brightness image uses the global sb display unit, counts image
    # retains its native units
    phot_plugin.dataset.selected = 'sb[DATA]'
    assert phot_plugin._obj.display_unit == 'MJy / sr'
    phot_plugin.dataset.selected = 'ct[DATA]'
    assert phot_plugin._obj.display_unit == 'ct'

    # change the global flux unit (also changes the spectrum viewer display)
    uc.flux_unit = 'Jy'
    assert deconfigged_helper._app._get_display_unit('spectral_y') == 'Jy'

    phot_plugin.dataset.selected = 'sb[DATA]'
    assert phot_plugin._obj.display_unit == 'Jy / sr'
    phot_plugin.background_value = 0
    phot_plugin.pixel_area = 1
    result, _ = phot_plugin.calculate_photometry()
    expected_sum = (4 * u.MJy * (1 * u.arcsec ** 2).to(u.sr) / u.sr).to(u.Jy)
    assert_quantity_allclose(result['sum'][0], expected_sum)
    assert_quantity_allclose(result['mean'][0], 1 * u.MJy / u.sr)

    # counts data is unaffected by the global flux unit change
    phot_plugin.dataset.selected = 'ct[DATA]'
    assert phot_plugin._obj.display_unit == 'ct'
    phot_plugin.background_value = 0
    result, _ = phot_plugin.calculate_photometry()
    assert_quantity_allclose(result['sum'][0], 8 * u.count)
    assert_quantity_allclose(result['mean'][0], 2 * u.count)


@pytest.mark.parametrize('helper_name', ['imviz_helper', 'deconfigged_helper'])
def test_aper_phot_wcs_aligned_mixed_units(helper_name, image_2d_wcs, request):
    """
    Mixed-unit images aligned by WCS via the Orientation plugin: photometry
    from a sky region should retain each dataset's applicable units.
    """
    helper = request.getfixturevalue(helper_name)
    helper.load(NDData(np.ones((10, 10)), wcs=image_2d_wcs, unit=u.MJy / u.sr),
                data_label='sb', format='Image')
    helper.load(NDData(np.full((10, 10), 2.0), wcs=image_2d_wcs, unit=u.count),
                data_label='ct', format='Image')

    helper.plugins['Orientation'].align_by = 'WCS'

    sky_region = RectanglePixelRegion(center=PixCoord(x=5, y=5),
                                      width=2, height=2).to_sky(image_2d_wcs)
    helper.plugins['Subset Tools'].import_region(sky_region)

    phot_plugin = helper.plugins['Aperture Photometry']
    phot_plugin.aperture.selected = 'Subset 1'
    phot_plugin.background.selected = 'Manual'

    expected = {'sb[DATA]': ('MJy / sr',
                             4 * u.MJy * (1 * u.arcsec ** 2).to(u.sr) / u.sr,
                             1 * u.MJy / u.sr),
                'ct[DATA]': ('ct', 8 * u.count, 2 * u.count)}
    for label, (display_unit, expected_sum, expected_mean) in expected.items():
        phot_plugin.dataset.selected = label
        assert phot_plugin._obj.display_unit == display_unit
        phot_plugin.background_value = 0
        phot_plugin.pixel_area = 1
        result, _ = phot_plugin.calculate_photometry()
        assert result['data_label'][0] == label
        assert_quantity_allclose(result['sum'][0], expected_sum)
        assert_quantity_allclose(result['mean'][0], expected_mean)


def test_aper_phot_unitless_data_with_global_units(deconfigged_helper, image_2d_wcs):
    """
    Unitless (dimensionless) data should not claim the app-wide display
    units set by other datasets, and photometry should return plain values.
    """
    deconfigged_helper.load(NDData(np.ones((10, 10)), wcs=image_2d_wcs, unit=u.MJy / u.sr),
                            data_label='sb', format='Image')
    deconfigged_helper.load(NDData(np.full((10, 10), 2.0), wcs=image_2d_wcs),
                            data_label='unitless', format='Image')
    assert deconfigged_helper.plugins['Unit Conversion'].flux_unit.selected == 'MJy'

    deconfigged_helper.plugins['Subset Tools'].import_region(
        RectanglePixelRegion(center=PixCoord(x=5, y=5), width=2, height=2))
    phot_plugin = deconfigged_helper.plugins['Aperture Photometry']
    phot_plugin.aperture.selected = 'Subset 1'
    phot_plugin.background.selected = 'Manual'

    phot_plugin.dataset.selected = 'unitless[DATA]'
    assert phot_plugin._obj.display_unit == ''
    assert not phot_plugin._obj._has_display_unit_support

    phot_plugin.background_value = 0
    result, _ = phot_plugin.calculate_photometry()
    assert not isinstance(result['sum'][0], u.Quantity)
    assert_allclose(result['sum'][0], 8)


def test_aper_phot_load_table_into_data_collection(deconfigged_helper, image_2d_wcs):
    """
    Test that aperture photometry table can be loaded back into the data collection
    using the 'Load into App' functionality.
    """
    # Load data
    data = NDData(np.ones((10, 10)) * 100, wcs=image_2d_wcs)
    deconfigged_helper.load(data, data_label='test_image')

    # Create multiple apertures
    reg1 = CirclePixelRegion(center=PixCoord(x=3.5, y=3.5), radius=2.0)
    deconfigged_helper.plugins['Subset Tools'].import_region(reg1)

    reg2 = CirclePixelRegion(center=PixCoord(x=6.5, y=6.5), radius=3.0)
    deconfigged_helper.plugins['Subset Tools'].combination_mode = 'new'
    deconfigged_helper.plugins['Subset Tools'].import_region(reg2)

    # Perform aperture photometry on both subsets
    phot_plugin = deconfigged_helper.plugins['Aperture Photometry']
    phot_plugin.aperture.selected = 'Subset 1'
    phot_plugin.calculate_photometry()

    phot_plugin.aperture.selected = 'Subset 2'
    phot_plugin.calculate_photometry()

    # Verify the table has results
    phot_table = phot_plugin.export_table()
    assert len(phot_table) == 2

    # Now test loading the table back into the data collection
    # Open the loader panel
    phot_plugin._obj.table.loader_panel_ind = 0

    # Access the object loader via the loaders property
    loaders = phot_plugin._obj.table.user_api.loaders
    object_loader = loaders['object']

    # The object should be set to the table
    assert object_loader.object is not None
    assert len(object_loader.object) == 2

    # Verify the loaded table has the expected columns
    loaded_table = object_loader.object
    assert 'xcenter' in loaded_table.colnames
    assert 'ycenter' in loaded_table.colnames
    assert 'sum' in loaded_table.colnames
    assert 'data_label' in loaded_table.colnames
    assert 'subset_label' in loaded_table.colnames

    # Verify the table can be accessed and has correct data
    assert len(loaded_table) == 2
    assert loaded_table['id'][0] == 1
    assert loaded_table['id'][1] == 2


# Units that can be converted without spectral density equivalencies
# (i.e., same physical type, just different scale)
IMAGE_SB_UNITS = ['MJy / sr', 'Jy / sr', 'mJy / sr']


def _compare_image_table_units(orig_tab, new_tab, orig_unit, new_unit):
    """
    Compare two photometry tables with different units row by row,
    and verify the units are as expected and values are equivalent once converted.
    """
    assert len(orig_tab) == len(new_tab)

    for i, row in enumerate(orig_tab):
        new_unit_str = new_tab[i]['unit'] or '-'
        orig_unit_str = row['unit'] or '-'
        if new_unit_str != '-' and orig_unit_str != '-':
            new_u = u.Unit(new_unit_str)
            new_val = float(new_tab[i]['result']) * new_u

            orig_u = u.Unit(orig_unit_str)
            orig_val = float(row['result']) * orig_u

            # Convert original value to new unit
            orig_converted = flux_unit_conversion(
                orig_val.value, orig_u, new_u, equivalencies=[])

            # Low rtol for match since phot table is rounded
            assert_quantity_allclose(orig_converted, new_val, rtol=1e-03)


@pytest.mark.parametrize("sb_unit", [u.Unit(x) for x in IMAGE_SB_UNITS])
@pytest.mark.parametrize("new_sb_unit", [u.Unit(x) for x in IMAGE_SB_UNITS])
def test_deconfigged_image_aperphot_unit_conversions(deconfigged_helper, image_2d_wcs,
                                                     sb_unit, new_sb_unit):
    """
    Test deconfigged aperture photometry with unit conversions for 2D images
    in surface brightness units (e.g., MJy/sr, Jy/sr).

    The aperture photometry plugin should respect the choice of flux unit
    selected in the Unit Conversion plugin, and inputs and results should
    be converted based on selection.
    """
    if new_sb_unit == sb_unit:  # skip 'converting' to same unit
        return

    # Get string representations
    sb_unit_str = sb_unit.to_string()
    new_sb_unit_str = new_sb_unit.to_string()

    # Create 2D image data with specified surface brightness unit
    # Use values that are easy to verify (e.g., array of 10s)
    data_values = np.ones((10, 10)) * 10.0
    data = NDData(data_values, wcs=image_2d_wcs, unit=sb_unit_str)

    # Load data into deconfigged
    deconfigged_helper.load(data, data_label='test_image')

    # Get plugins
    st = deconfigged_helper.plugins['Subset Tools']
    ap = deconfigged_helper.plugins['Aperture Photometry']
    uc = deconfigged_helper.plugins['Unit Conversion']

    # Load aperture - simple rectangle for predictable results
    aper = RectanglePixelRegion(center=PixCoord(x=5, y=5), width=2, height=2)
    st.import_region(aper, combination_mode='new')

    # Select dataset and aperture in plugin
    ap.dataset.selected = 'test_image[DATA]'
    ap.aperture.selected = 'Subset 1'

    # Check initial unit traitlets are set correctly
    assert ap._obj.display_unit == sb_unit_str
    # Get the flux unit (without the solid angle) for flux_scaling_display_unit
    flux_unit = sb_unit * u.sr
    assert ap._obj.flux_scaling_display_unit == flux_unit.to_string()

    # Set background to manual for easier comparison
    ap.background.selected = 'Manual'
    ap.background_value = 1.0
    ap.flux_scaling = 1.0

    # Do aperture photometry with initial units
    ap._obj.vue_do_aper_phot()
    orig_tab = Table(ap._obj.results)

    # Change to new unit via Unit Conversion plugin
    # The flux unit dropdown controls the numerator of the surface brightness
    new_flux_unit = new_sb_unit * u.sr
    uc.flux_unit.selected = new_flux_unit.to_string()

    # Verify display units in aperture phot plugin reflect the change
    assert ap._obj.display_unit == new_sb_unit_str
    assert ap._obj.flux_scaling_display_unit == new_flux_unit.to_string()

    # Verify background and flux scaling were converted to new unit
    # Convert expected value from original to new unit
    expected_bg = (1.0 * flux_unit).to(new_flux_unit).value
    assert_allclose(ap.background_value, expected_bg, rtol=1e-5)

    expected_flux_scaling = (1.0 * flux_unit).to(new_flux_unit).value
    assert_allclose(ap._obj.flux_scaling, expected_flux_scaling, rtol=1e-5)

    # Do aperture photometry with new units
    ap._obj.vue_do_aper_phot()
    new_tab = Table(ap._obj.results)

    # Make sure results actually changed (not just reusing old results)
    assert not np.all(orig_tab == new_tab)

    # Compare output tables row by row
    _compare_image_table_units(orig_tab, new_tab, sb_unit, new_sb_unit)

    # Plugin should be exist in plugin tray while an image viewer exists
    app = deconfigged_helper._app
    assert ap._obj.irrelevant_msg == ''
    tray_labels = [ti['label'] for ti in app.state.tray_items]
    ap_index = tray_labels.index('Aperture Photometry')
    assert app.state.tray_items[ap_index]['is_relevant']

    app.vue_destroy_viewer_item(app.get_viewer_ids()[0])
    assert app.get_viewer_ids() == []

    # Plugin should now not exist in plugin tray since no image viewers remain
    assert ap._obj.irrelevant_msg != ''
    assert not app.state.tray_items[ap_index]['is_relevant']
