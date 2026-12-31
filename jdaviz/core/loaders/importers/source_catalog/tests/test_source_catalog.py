from astropy.coordinates import ICRS, SkyCoord
from astropy.table import Table, QTable
import astropy.units as u
from jdaviz.core.loaders.importers.source_catalog.source_catalog import SourceCatalogImporter
import numpy as np
from numpy.testing import assert_allclose
import pytest
from regions import PixCoord


def test_coord_column_detection(deconfigged_helper):
    """
    Test automatic detection of RA/Dec columns with various naming
    conventions, and that non-coordinate columns are not misidentified as
    coordinate columns (e.g 'radial' which contains 'ra' but should not be
    identified as 'Ra'). Examine final output for the user: col_ra and col_dec
    attributes of the importer.
    """

    # Variations of 'ra' and 'dec' that should be correctly identified as coordinate columns
    # testing a mix of case/delimeter variations
    ra_variations = ['Right_Ascension', 'ra', 'radeg',
                     'radegrees', 'right-ascension-Degrees', 'rightascension_deg',
                     'raobj', 'objra', 'sourcera', 'Rasource', 'raj2000', 'ra2000',
                     'worldra', 'targra', 'sci-ra']
    dec_variations = ['declination', 'dec', 'dec_deg',
                      'dec-degrees', 'declination_degrees', 'declinationdeg',
                      'decobj', 'objdec', 'DECsource', 'sourcedec', 'decJ2000',
                      'dec2000', 'world_dec', 'targdec', 'SCI_dec']

    for ra, dec in zip(ra_variations, dec_variations):
        tab = QTable({ra: [10.0], dec: [-5.0]})

        ldr = deconfigged_helper.loaders['object']
        ldr.object = tab
        ldr.format = 'Source Catalog'
        importer = ldr.importer

        # make sure the coordinate columns were correctly identified
        assert importer.col_ra == ra
        assert importer.col_dec == dec

    # check that certain strings that contain 'ra' and 'dec' substrings are not
    # misidentified as coordinate columns
    tab = QTable({'radial_velocity': [10.0], 'fluxradius': [5.0], 'decrement': [1.0]})
    ldr = deconfigged_helper.loaders['object']
    ldr.object = tab
    # without detected RA/Dec (or X/Y) columns, Source Catalog is not a valid format
    assert 'Source Catalog' not in ldr.format.choices


def test_pixel_column_detection(deconfigged_helper):
    """
    Test automatic detection of x/y columns with various naming
    conventions, and that non-pixel-coordinate columns are not misidentified as
    pixel-coordinate columns (e.g 'galaxy' which contains 'x' but should not be
    identified as x pixel-coordinate).
    """

    x_variations = ['X', 'xpix', 'xpixel', 'pixel_x', 'x_coord', 'xsource']
    y_variations = ['Y', 'ypix', 'ypixel', 'pixel_y', 'y_coord', 'ysource']

    variations_to_pass = list(zip(x_variations, y_variations))

    for v in variations_to_pass:
        x, y = v  # unpack RA and Dec column names
        tab = QTable({x: [10.0], y: [5.0]})

        ldr = deconfigged_helper.loaders['object']
        ldr.object = tab
        ldr.format = 'Source Catalog'
        importer = ldr.importer

        # make sure the coordinate columns were correctly identified
        assert importer.col_x == x
        assert importer.col_y == y

    # check that certain strings that contain 'x' and 'y' substrings are not
    # misidentified as pixel coordinate columns
    tab = QTable({'galaxy': [10.0], 'parallax': [5.0], 'velocity': [1.0]})
    ldr = deconfigged_helper.loaders['object']
    ldr.object = tab
    # without detected X/Y (or RA/Dec) columns, Source Catalog is not a valid format
    assert 'Source Catalog' not in ldr.format.choices


def test_skycoord_column_detection(deconfigged_helper):
    """
    Test automatic detection of ra/dec columns when input catalog has a column of SkyCoord objects.
    """
    ra = [149.0, 150.0, 151.0] * u.degree
    dec = [1.9, 2.0, 2.1] * u.degree
    x = [1, 2, 3]
    y = [4, 5, 6]

    # Success: SkyCoord instance
    ldr = deconfigged_helper.loaders['object']
    ldr.object = QTable({'coords': SkyCoord(ra=ra, dec=dec), 'x': x, 'y': y})
    ldr.format = 'Source Catalog'
    importer = ldr.importer

    # make sure the coordinate columns were correctly identified
    assert isinstance(importer.input['coords'], SkyCoord)
    assert 'SkyCoord_RA' in importer.output.keys()
    assert 'SkyCoord_Dec' in importer.output.keys()


def test_pixcoord_column_detection(deconfigged_helper):
    """
    If a PixCoord object is passed to the catalog importer, parse it into X/Y pixel columns.
    """
    ra = [149.0, 150.0, 151.0] * u.degree
    dec = [1.9, 2.0, 2.1] * u.degree
    x = [1, 2, 3]
    y = [4, 5, 6]

    # Success: PixCoord instance
    ldr = deconfigged_helper.loaders['object']
    ldr.object = QTable({'coords': SkyCoord(ra=ra, dec=dec), 'pix': PixCoord(x=x, y=y)})
    ldr.format = 'Source Catalog'
    importer = ldr.importer

    # make sure x and y are ignored
    assert isinstance(importer.input['pix'][0], PixCoord)
    assert 'X' in importer.output.keys()
    assert 'Y' in importer.output.keys()


def test_roman_catalog_detection(deconfigged_helper):
    """
    Test automatic detection of ra/dec columns when input catalog has multiple columns that could
    be interpreted as coordinates (e.g., 'ra', 'ra_centroid', 'ra_err'), which will be the case
    for Roman photometric catalogs. SourceCatalogImporter should default to the first match,
    but should exclude uncertainty or window columns like 'ra_min' or 'ra_err'.
    """
    ra = [149.0, 150.0, 151.0] * u.degree
    dec = [1.9, 2.0, 2.1] * u.degree
    x = [1, 2, 3]
    y = [4, 5, 6]

    tab = QTable({'ra_err': ra, 'dec_err': dec,
                  'ra': ra, 'dec': dec,
                  'ra_centroid': ra, 'dec_centroid': dec,
                  'ra_min': ra, 'dec_min': dec,
                  'x': x, 'y': y,
                  'x_model': x, 'y_model': y})

    ldr = deconfigged_helper.loaders['object']
    ldr.object = tab
    ldr.format = 'Source Catalog'
    importer = ldr.importer

    # make sure the coordinate columns default to the first not-excluded match
    assert importer.col_ra == 'ra'
    assert importer.col_dec == 'dec'
    assert importer.col_x == 'x'
    assert importer.col_y == 'y'


def test_catalog_importer_is_valid(deconfigged_helper):
    """Test _check_is_valid for SourceCatalogImporter: success and failure cases."""
    resolver = deconfigged_helper.loaders['object']._obj

    # Success: non-empty table
    importer = SourceCatalogImporter(app=deconfigged_helper._app,
                                     resolver=resolver, parser=None,
                                     input=Table({'ra': [10.0, 20.0],
                                                  'dec': [-5.0, 10.0]}))
    assert importer._check_is_valid() == ''

    # Failure: non-table input
    importer._input = 'not_a_catalog'
    assert importer._check_is_valid() == 'Input must be an astropy Table or QTable.'

    # Failure: empty table
    importer._input = Table()
    assert importer._check_is_valid() == 'Input table is empty.'


@pytest.mark.parametrize('frame_selected, equinox_selected', [
    pytest.param('icrs', 'J2000.0', id='icrs'),
    pytest.param('fk5', 'B1950.0', id='fk5'),
    pytest.param('fk4', 'B1950.0', id='fk4'),
    pytest.param('galactic', 'J2000.0', id='galactic'),
    pytest.param('ecliptic', 'J2000.0', id='ecliptic'),
])
def test_catalog_loader_coord_frame(deconfigged_helper, frame_selected, equinox_selected):
    """
    Test coordinate frame / equinox selection in the Source Catalog loader for all
    supported frames: icrs, fk5, fk4, galactic, ecliptic.
    """
    ra_input = np.array([83.6287, 299.8681, 187.7059])
    dec_input = np.array([-5.4230, 40.7339, 12.3911])

    input_table = QTable({
        'ra': ra_input * u.deg,
        'dec': dec_input * u.deg,
    })

    ldr = deconfigged_helper.loaders['object']
    ldr.object = input_table
    ldr.format = 'Source Catalog'
    importer = ldr.importer

    importer.coord_frame.selected = frame_selected
    importer.coord_equinox.selected = equinox_selected

    importer()

    dc = deconfigged_helper._app.data_collection
    assert 'Source Catalog' in dc.labels

    loaded = dc['Source Catalog'].get_object(QTable)
    ra_col = dc['Source Catalog'].meta['_jdaviz_loader_ra_col']
    dec_col = dc['Source Catalog'].meta['_jdaviz_loader_dec_col']

    ra_loaded = loaded[ra_col].to(u.deg).value
    dec_loaded = loaded[dec_col].to(u.deg).value

    # if 'ecliptic' is set, use 'barycentrictrueecliptic' for the frame name
    _frame_name_map = {'ecliptic': 'barycentrictrueecliptic'}

    if frame_selected == 'icrs':
        assert_allclose(ra_loaded, ra_input)
        assert_allclose(dec_loaded, dec_input)
    else:
        frame = _frame_name_map.get(frame_selected, frame_selected)
        kwargs = {'frame': frame}
        if equinox_selected not in ['', 'J2000'] and frame_selected != 'galactic':
            kwargs['equinox'] = equinox_selected
        sc_input = SkyCoord(ra_input * u.deg, dec_input * u.deg, **kwargs)
        sc_icrs = sc_input.transform_to(ICRS())
        assert_allclose(ra_loaded, sc_icrs.ra.deg)
        assert_allclose(dec_loaded, sc_icrs.dec.deg)


def test_coord_frame_default_and_reset(deconfigged_helper):
    """coord_frame and coord_equinox should default to icrs/J2000.0 when ra/dec are detected,
    '----' otherwise, and reset to '----' when ra or dec is unselected."""

    # table with detectable ra/dec columns: coord_frame/equinox should start as icrs/J2000.0
    tab = QTable({'ra': [10.0] * u.deg, 'dec': [-5.0] * u.deg})
    ldr = deconfigged_helper.loaders['object']
    ldr.object = tab
    ldr.format = 'Source Catalog'
    importer = ldr.importer

    # defaults, ra and dec cols autodetected so coord frame and equinox should
    # also be set to their defaults
    assert importer.col_ra.selected == 'ra'
    assert importer.col_dec.selected == 'dec'
    assert importer.coord_frame.selected == 'icrs'
    assert importer.coord_equinox.selected == 'J2000.0'

    # unselecting only ra resets both to '----'
    importer.col_ra.selected = '---'
    assert importer.coord_frame.selected == '----'
    assert importer.coord_equinox.selected == '----'

    # re-selecting ra when dec is already selected restores both defaults
    importer.col_ra.selected = 'ra'
    assert importer.coord_frame.selected == 'icrs'
    assert importer.coord_equinox.selected == 'J2000.0'

    # unselecting dec also resets both
    importer.col_dec.selected = '---'
    assert importer.coord_frame.selected == '----'
    assert importer.coord_equinox.selected == '----'

    # table with no detectable ra/dec columns: Source Catalog is not a valid format
    tab2 = QTable({'flux': [1.0], 'name': ['src']})
    ldr.object = tab2
    assert 'Source Catalog' not in ldr.format.choices


def test_import_enabled_disabled(deconfigged_helper):
    """
    Verify that import is disabled unless a complete RA/Dec or X/Y coordinate
    column pair is selected, that an incomplete pair (only RA, only Dec, only
    X, or only Y) disables import, and that selecting the same column for
    both RA and Dec disables import.
    """
    tab = QTable({'ra': [10.0] * u.deg, 'dec': [-5.0] * u.deg,
                 'x': [1.0], 'y': [2.0]})
    ldr = deconfigged_helper.loaders['object']
    ldr.object = tab
    ldr.format = 'Source Catalog'
    importer = ldr.importer

    # ra/dec and x/y are all auto-detected, so import should be enabled by default
    assert importer.col_ra.selected == 'ra'
    assert importer.col_dec.selected == 'dec'
    assert importer.col_x.selected == 'x'
    assert importer.col_y.selected == 'y'
    assert len(importer._obj.import_disabled_msg) == 0

    # unselecting ra/dec leaves a valid x/y pair, so import should remain enabled
    importer.col_ra.selected = '---'
    importer.col_dec.selected = '---'
    assert len(importer._obj.import_disabled_msg) == 0

    # unselecting x too (y still selected) is an incomplete pair, with no
    # other valid pair available, so import should be disabled
    importer.col_x.selected = '---'
    assert len(importer._obj.import_disabled_msg) > 0

    # unselecting y as well leaves no pair at all selected, still disabled
    importer.col_y.selected = '---'
    assert len(importer._obj.import_disabled_msg) > 0

    # re-selecting only x (without y) is still an incomplete pair, import disabled
    importer.col_x.selected = 'x'
    assert len(importer._obj.import_disabled_msg) > 0

    # with both x and y selected again, import should be enabled
    importer.col_y.selected = 'y'
    assert len(importer._obj.import_disabled_msg) == 0

    # re-selecting ra/dec (valid pair) keeps import enabled, even though x/y is also valid
    importer.col_ra.selected = 'ra'
    importer.col_dec.selected = 'dec'
    assert len(importer._obj.import_disabled_msg) == 0

    # selecting the same column for ra and dec disables import, even though x/y is valid
    importer.col_dec.selected = 'ra'
    assert len(importer._obj.import_disabled_msg) > 0


@pytest.mark.parametrize('has_col_unit', [False, True])
def test_string_decimal_coords_roundtrip_ecsv(deconfigged_helper, tmp_path, has_col_unit):
    """
    Regression test for #4000: re-importing an ECSV catalog whose RA/Dec columns
    are unitless decimal strings should use the column's angle unit (if present)
    or the selected unit dropdown instead of raising UnitsError.
    """
    ra_vals = [150.123, 150.456]
    dec_vals = [2.123, -2.456]
    tab_cls = Table if has_col_unit else QTable
    tab = tab_cls({
        'Right Ascension (degrees)': [str(v) for v in ra_vals],
        'Declination (degrees)': [str(v) for v in dec_vals],
    })
    if has_col_unit:
        tab['Right Ascension (degrees)'].unit = u.deg
        tab['Declination (degrees)'].unit = u.deg

    ecsv_path = tmp_path / 'catalog_export.ecsv'
    tab.write(ecsv_path, format='ascii.ecsv', overwrite=True)

    reloaded = tab_cls.read(ecsv_path)
    ldr = deconfigged_helper.loaders['object']
    ldr.object = reloaded
    ldr.format = 'Source Catalog'
    importer = ldr.importer

    out = importer.output
    assert_allclose(out['Right Ascension (degrees)'].to_value(u.deg), ra_vals)
    assert_allclose(out['Declination (degrees)'].to_value(u.deg), dec_vals)


def test_string_sexagesimal_coords(deconfigged_helper):
    """Colon-separated sexagesimal strings should respect the selected unit dropdown."""
    tab = QTable({
        'ra': ['10:00:00', '12:30:00'],
        'dec': ['+20:00:00', '-10:30:00'],
    })
    ldr = deconfigged_helper.loaders['object']
    ldr.object = tab
    ldr.format = 'Source Catalog'
    importer = ldr.importer
    importer._obj.col_ra_unit.selected = 'hour minute second'
    importer._obj.col_dec_unit.selected = 'degree arcmin arcsec'

    out = importer.output
    assert_allclose(out['ra'].to_value(u.deg), [150.0, 187.5])
    assert_allclose(out['dec'].to_value(u.deg), [20.0, -10.5])


def test_string_embedded_unit_coords(deconfigged_helper):
    """Strings with embedded angle units should preserve those units."""
    tab = QTable({
        'ra': ['10h00m00s', '12h30m00s'],
        'dec': ['+20d00m00s', '-10d30m00s'],
    })
    ldr = deconfigged_helper.loaders['object']
    ldr.object = tab
    ldr.format = 'Source Catalog'
    importer = ldr.importer

    out = importer.output
    assert_allclose(out['ra'].to_value(u.deg), [150.0, 187.5])
    assert_allclose(out['dec'].to_value(u.deg), [20.0, -10.5])


@pytest.mark.parametrize('ra_val, dec_val, match', [
    ('not_an_angle', '+20:00:00', "Could not parse RA column as string coordinates"),
    ('10h00m00s', 'not_an_angle', "Could not parse Dec column as string coordinates"),
])
def test_invalid_string_coords_raise_value_error(deconfigged_helper, ra_val, dec_val, match):
    """Invalid string coordinates should still raise a clear ValueError."""
    tab = QTable({
        'ra': [ra_val],
        'dec': [dec_val],
    })
    ldr = deconfigged_helper.loaders['object']
    with pytest.raises(ValueError, match=match):
        ldr.object = tab
        ldr.format = 'Source Catalog'
        _ = ldr.importer.output
