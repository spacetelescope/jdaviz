import numpy as np
import pytest
from astropy import units as u
from astropy.io import fits
from astropy.table import QTable, Table
from specutils import Spectrum

from jdaviz.core.loaders.importers.mos import mos
from jdaviz.core.loaders.importers.mos.mos import MOSImporter
from jdaviz.utils import in_dec_comps, in_ra_comps


def _write_x1d(path, flux_offset=0, **header):
    """
    Write a tabular 1D spectrum to ``path`` with ``header`` added to the table
    extension (where JWST stores e.g. ``SOURCEID``, ``SRCRA`` and ``SRCDEC``).
    """
    table = QTable({'wavelength': np.arange(1, 11) * u.um,
                    'flux': (np.arange(1, 11) + flux_offset) * u.Jy})
    hdu = fits.table_to_hdu(table)
    hdu.header.update(header)
    fits.HDUList([fits.PrimaryHDU(), hdu]).writeto(path)


class _MOSDirTests:
    """
    Shared setup for tests that import a ``mos_dir`` fixture (defined by each
    subclass). Not collected by pytest since the name doesn't start with 'test'.
    """
    @pytest.fixture(autouse=True)
    def _setup(self, deconfigged_helper, mos_dir):
        self.helper = deconfigged_helper
        self.helper._app.state.dev_mos_loader = True
        self.mos_dir = mos_dir

    def _loader_for_mos_dir(self, path=None):
        ldr = self.helper.loaders['file']
        ldr.filepath = str(path or self.mos_dir)
        return ldr


class TestMOSImporter(_MOSDirTests):
    """
    Tests for the MOS importer that all share a single on-disk MOS directory.
    """
    @pytest.fixture(scope='class')
    @classmethod
    def mos_dir(cls, tmp_path_factory, transposed_mos_spectrum2d_as_hdulist):
        """
        A MOS directory containing one of each supported product, plus one image
        product that passes the (cheap) header check but fails on import.
        """
        path = tmp_path_factory.mktemp('mos_root') / 'mosdir'
        path.mkdir()

        spectral_axis = np.arange(1, 11) * u.um
        for index in range(2):
            Spectrum(
                flux=(np.arange(1, 11) + index) * u.Jy, spectral_axis=spectral_axis).write(
                path / f'jw0000{index}_x1d.fits', format='tabular-fits'
            )

        # the 2D spectrum carries a spectral WCS matching the 1D spectra, so that
        # an auto-extracted spectrum is compatible with the 1D Spectrum viewer
        hdu = fits.ImageHDU(np.ones((5, 10)), name='SCI')
        hdu.header.update({'CTYPE1': 'WAVE', 'CUNIT1': 'um', 'CRVAL1': 1.0,
                           'CDELT1': 1.0, 'CRPIX1': 1.0,
                           'CTYPE2': 'LINEAR', 'CUNIT2': 'pix', 'CRVAL2': 1.0,
                           'CDELT2': 1.0, 'CRPIX2': 1.0, 'BUNIT': 'Jy'})
        fits.HDUList([fits.PrimaryHDU(), hdu]).writeto(path / 'jw00000_s2d.fits')

        fits.HDUList([fits.PrimaryHDU(), fits.ImageHDU(np.ones((8, 8)), name='SCI')]
                     ).writeto(path / 'jw00000_i2d.fits')

        # a 1D array in an image product: valid FITS, but can't be imported as an image
        fits.HDUList([fits.PrimaryHDU(), fits.ImageHDU(np.ones(8), name='SCI')]
                     ).writeto(path / 'jw00001_i2d.fits')

        Table({'label': [1, 2], 'ra': [1.0, 2.0], 'dec': [1.0, 2.0]}
              ).write(path / 'jw00000_cat.ecsv')

        transposed_mos_spectrum2d_as_hdulist.writeto(path / 'transposed_s2d.fits')

        return path

    def _assert_visible(self, viewer_label, expected):
        """
        Assert which entries the data menu of ``viewer_label`` reports as visible.
        """
        data_menu = self.helper.viewers[viewer_label].data_menu
        assert set(data_menu.data_labels_visible) == set(expected)

    def test_is_valid(self, tmp_path):
        resolver = self.helper.loaders['object']._obj
        importer = MOSImporter(app=self.helper._app,
                               resolver=resolver,
                               parser=None,
                               input=self.mos_dir)

        assert importer._check_is_valid() == ''

        importer._input = self.mos_dir / 'jw00000_x1d.fits'
        assert importer._check_is_valid() == 'MOS importer input must be a directory.'

        # 1D spectra are searched for recursively
        nested_dir = tmp_path / 'nested'
        (nested_dir / 'JWST' / 'product').mkdir(parents=True)
        fits.PrimaryHDU(np.arange(10.)).writeto(
            nested_dir / 'JWST' / 'product' / 'jw00001_x1d.fits')
        importer._input = nested_dir
        assert importer._check_is_valid() == ''

        empty_dir = tmp_path / 'empty'
        empty_dir.mkdir()
        importer._input = empty_dir
        assert (importer._check_is_valid() ==
                'Input directory does not contain any MOS 1D spectra matching *_x1d.fits.')

        # ignored files do not make an otherwise empty directory valid
        (empty_dir / 'MANIFEST.HTML').touch()
        assert (importer._check_is_valid() ==
                'Input directory does not contain any MOS 1D spectra matching *_x1d.fits.')

        hidden_dir = tmp_path / 'hidden'
        hidden_dir.mkdir()
        (hidden_dir / '.jw00004_x1d.fits').touch()
        importer._input = hidden_dir
        assert (importer._check_is_valid() ==
                'Input directory does not contain any MOS 1D spectra matching *_x1d.fits.')

        unsupported_file_dir = tmp_path / 'unsupported_file'
        unsupported_file_dir.mkdir()
        (unsupported_file_dir / 'jw00005_x1d.fits').touch()
        (unsupported_file_dir / 'notes.txt').touch()
        importer._input = unsupported_file_dir
        assert (importer._check_is_valid() ==
                'Input directory contains unsupported MOS file: notes.txt')

        spectrum_2d_and_image_dir = tmp_path / 'spectrum_2d_and_image'
        spectrum_2d_and_image_dir.mkdir()
        (spectrum_2d_and_image_dir / 'jw00006_s2d.fits').touch()
        (spectrum_2d_and_image_dir / 'jw00006_i2d.fits').touch()
        importer._input = spectrum_2d_and_image_dir
        assert (importer._check_is_valid() ==
                'Input directory does not contain any MOS 1D spectra matching *_x1d.fits.')

    def test_import_all(self):
        ldr = self._loader_for_mos_dir()
        assert ldr.format.choices == ['MOS']

        importer = ldr.importer._obj
        # the data-label defaults to a prefix based on the directory name, with one
        # suffix per file
        assert importer.data_label_is_prefix
        assert importer.data_label_value == 'mosdir'
        # use set to avoid any potential ordering issues
        assert set(importer.data_label_suffices) == {
            '_jw00000_cat', '_jw00000_i2d', '_jw00000_s2d',
            '_jw00000_x1d', '_jw00001_i2d', '_jw00001_x1d',
            '_transposed_s2d'
        }
        assert [item['count'] for item in importer.product_items] == [2, 2, 2, 1]
        assert importer.product_types == ['spectrum1d', 'spectrum2d', 'image', 'catalog']
        # the directory provides its own catalog, so none is built from the input
        assert importer.catalog_from_input is False

        # each product type defaults to creating its own (compatible) viewer
        assert importer.viewer.create_new.selected == '1D Spectrum'
        assert importer.viewer_2d.create_new.selected == '2D Spectrum'
        assert importer.viewer_image.create_new.selected == 'Image'
        assert importer.viewer_catalog.create_new.selected == 'Source Catalog Table'

        # MOS directories are expected to provide their own 1D spectra
        assert importer.auto_extract_2d is False

        ldr.load()

        assert set((data.label for data in self.helper._app.data_collection)) == {
            'mosdir_jw00000_cat', 'mosdir_jw00000_i2d', 'mosdir_jw00000_s2d',
            'mosdir_jw00000_x1d', 'mosdir_jw00001_x1d', 'mosdir_transposed_s2d'
        }

        viewers = self.helper.viewers
        assert set(viewers.keys()) == {'1D Spectrum', '2D Spectrum', 'Image',
                                       'Source Catalog Table'}
        assert set(viewers['1D Spectrum'].data_menu.data_labels_loaded) == {
            'mosdir_jw00000_x1d', 'mosdir_jw00001_x1d'}
        assert set(viewers['2D Spectrum'].data_menu.data_labels_loaded) == {'mosdir_jw00000_s2d',
                                                                            'mosdir_transposed_s2d'}
        assert viewers['Image'].data_menu.data_labels_loaded == ['mosdir_jw00000_i2d']
        assert viewers['Source Catalog Table'].data_menu.data_labels_loaded == ['mosdir_jw00000_cat']  # noqa

        # everything is loaded into the viewers, but only one entry per viewer should
        # be visible (both in the data menu and in the layers drawn by the viewer)
        for viewer_label, visible_label in (('1D Spectrum', 'mosdir_jw00000_x1d'),
                                            ('2D Spectrum', 'mosdir_jw00000_s2d'),
                                            ('Image', 'mosdir_jw00000_i2d')):
            self._assert_visible(viewer_label, [visible_label])

            layers = self.helper._app.get_viewer(viewer_label).layers
            assert [layer.layer.label
                    for layer in layers if layer.state.visible] == [visible_label]

            drawn = {layer.layer.label: layer.line_mark.visible
                     for layer in layers if getattr(layer, 'line_mark', None) is not None}
            assert [label for label, visible in drawn.items() if visible] == [
                label for label in [visible_label] if label in drawn]

        # the single failing file is reported inline (and in the logger history)
        messages = importer.loader_message_items
        assert [item['color'] for item in messages] == ['error', 'warning']
        assert messages[0]['text'].startswith("Failed to import 'jw00001_i2d.fits': ")
        assert messages[1]['text'] == ('1 of 7 files could not be imported '
                                       '(jw00001_i2d.fits).')

    def test_data_label_suffices_strip_directory_name(self, tmp_path):
        """
        A leading directory name is stripped from the per-file suffix (since it is
        already the default data-label prefix), but only at a separator boundary.
        """
        dir_path = tmp_path / 'jw01234'
        dir_path.mkdir()
        for filename in ('jw01234_s001_x1d.fits',  # stripped at '_'
                         'jw01234-o001_x1d.fits',  # stripped at '-'
                         'jw01234_s002_x1d.fits.gz',  # stripped after removing extension
                         'jw012345_x1d.fits',  # partial match, left intact
                         'other_x1d.fits'):  # no match, left intact
            fits.PrimaryHDU(np.arange(10.)).writeto(dir_path / filename)

        resolver = self.helper.loaders['object']._obj
        importer = MOSImporter(app=self.helper._app,
                               resolver=resolver,
                               parser=None,
                               input=dir_path)

        assert importer.data_label_value == 'jw01234'
        assert set(importer.data_label_suffices) == {
            '_s001_x1d', '_o001_x1d', '_s002_x1d', '_jw012345_x1d', '_other_x1d'}

    def test_reimport_into_existing_viewers(self):
        """
        Re-importing a directory into the viewers created by an earlier import must
        still leave only a single entry visible. Every entry is overwritten by the
        second import, so each one is both already-loaded and newly-imported.
        """
        self._loader_for_mos_dir().load()

        loaded = ['mosdir_jw00000_x1d', 'mosdir_jw00001_x1d']
        assert sorted(self.helper.viewers['1D Spectrum'].data_menu.data_labels_loaded) == loaded
        self._assert_visible('1D Spectrum', ['mosdir_jw00000_x1d'])

        # import the same directory again, this time into the now-existing viewers
        ldr = self._loader_for_mos_dir()
        importer = ldr.importer._obj
        for viewer_select, viewer_label in ((importer.viewer, '1D Spectrum'),
                                            (importer.viewer_2d, '2D Spectrum'),
                                            (importer.viewer_image, 'Image'),
                                            (importer.viewer_catalog, 'Source Catalog Table')):
            viewer_select.create_new.selected = ''
            viewer_select.selected = [viewer_label]
        ldr.load()

        # the entries were overwritten rather than duplicated, and only the first is
        # left visible
        assert sorted(self.helper.viewers['1D Spectrum'].data_menu.data_labels_loaded) == loaded
        self._assert_visible('1D Spectrum', ['mosdir_jw00000_x1d'])
        self._assert_visible('2D Spectrum', ['mosdir_jw00000_s2d'])
        self._assert_visible('Image', ['mosdir_jw00000_i2d'])

    def test_preexisting_data_left_visible(self):
        """
        Data the user loaded before the import isn't touched, even though everything
        the import itself adds (beyond the first entry) is hidden.
        """
        self.helper.load(Spectrum(flux=np.arange(1, 11) * u.Jy,
                                  spectral_axis=np.arange(1, 11) * u.um),
                         format='1D Spectrum', data_label='preexisting')
        self._assert_visible('1D Spectrum', ['preexisting'])

        ldr = self._loader_for_mos_dir()
        importer = ldr.importer._obj
        importer.viewer.create_new.selected = ''
        importer.viewer.selected = ['1D Spectrum']
        ldr.load()

        self._assert_visible('1D Spectrum', ['preexisting', 'mosdir_jw00000_x1d'])

    def test_auto_extract_2d(self):
        ldr = self._loader_for_mos_dir()
        importer = ldr.importer._obj
        importer.auto_extract_2d = True

        ldr.load()

        labels = [data.label for data in self.helper._app.data_collection]
        # the 2D spectrum (and its extraction) are imported after the other
        # products, since auto-extraction can't happen within ``batch_load``
        assert set(labels) == {'mosdir_jw00000_cat', 'mosdir_jw00000_i2d',
                               'mosdir_jw00000_x1d', 'mosdir_jw00001_x1d',
                               'mosdir_jw00000_s2d', 'mosdir_jw00000_s2d (auto-ext)',
                               'mosdir_transposed_s2d', 'mosdir_transposed_s2d (auto-ext)'}

        # the auto-extracted spectrum joins the imported 1D spectra, but isn't visible
        spectrum_1d_menu = self.helper.viewers['1D Spectrum'].data_menu
        assert set(spectrum_1d_menu.data_labels_loaded) == {'mosdir_jw00000_x1d',
                                                            'mosdir_jw00001_x1d',
                                                            'mosdir_jw00000_s2d (auto-ext)',
                                                            'mosdir_transposed_s2d (auto-ext)'}
        self._assert_visible('1D Spectrum', ['mosdir_jw00000_x1d'])

        # Check some messages in the logger
        auto_extraction_msg = ('The extracted 1D spectrum was generated automatically. '
                               'See the 2D spectral extraction plugin for details or '
                               'to perform a custom extraction.')
        transpose_msg = 'Transposed input data to'
        image_failure_logger_msg = 'files could not be imported (jw00001_i2d.fits).'

        logger = self.helper.plugins['Logger'].history
        auto_extraction_msgs = [msg for msg in logger if auto_extraction_msg in msg['text']]
        assert len(auto_extraction_msgs) == 2
        assert any([transpose_msg in msg['text'] for msg in logger])
        assert any([image_failure_logger_msg in msg['text'] for msg in logger])

        # Check the loader messages for the image failure message
        image_failure_loader_msg = 'Input is not a supported image data type.'
        # the image failure message is purposefully left in the
        # loader message items per _report_import_summary
        assert any([image_failure_loader_msg in msg['text']
                    for msg in importer.loader_message_items])


class TestMOSCatalogFromInput(_MOSDirTests):
    """
    Tests for building a source catalog from the imported data when the MOS
    directory doesn't provide one.
    """
    @pytest.fixture(scope='class')
    @classmethod
    def mos_dir(cls, tmp_path_factory):
        path = tmp_path_factory.mktemp('mos_catalog_root') / 'mos_no_cat'
        path.mkdir()

        # source 101 has two spectra and should only appear once in the catalog
        _write_x1d(path / 'jw00000_x1d.fits', 0, SOURCEID=101, SRCRA=10.0, SRCDEC=-5.0)
        _write_x1d(path / 'jw00001_x1d.fits', 1, SOURCEID=101, SRCRA=10.0, SRCDEC=-5.0)
        # without SRCRA/SRCDEC, fall back on other RA/Dec-like keywords, skipping
        # any whose value isn't numeric
        _write_x1d(path / 'jw00002_x1d.fits', 2, SOURCEID=102, RADESYS='ICRS',
                   RA_OBJ=20.0, DEC_OBJ=5.0)
        # sources without a position or ID can't be placed in the catalog
        _write_x1d(path / 'jw00003_x1d.fits', 3, SOURCEID=103)
        _write_x1d(path / 'jw00004_x1d.fits', 4, SRCRA=30.0, SRCDEC=15.0)
        return path

    @pytest.fixture(scope='class')
    @classmethod
    def no_source_ids_dir(cls, tmp_path_factory):
        """
        A minimal MOS directory whose single spectrum has a position but no source ID.
        """
        path = tmp_path_factory.mktemp('mos_no_source_ids_root') / 'no_source_ids'
        path.mkdir()
        _write_x1d(path / 'jw00000_x1d.fits', SRCRA=10.0, SRCDEC=-5.0)
        return path

    def _load(self, path=None):
        ldr = self._loader_for_mos_dir(path)
        importer = ldr.importer._obj
        ldr.load()
        return importer

    def test_catalog_built_from_metadata(self):
        importer = self._load()
        assert importer.catalog_from_input is True

        dc = self.helper._app.data_collection
        catalog = dc['mos_no_cat_catalog'].get_object(QTable)
        assert list(catalog['ID']) == [101, 102]
        np.testing.assert_allclose(catalog['RA'].to_value(u.deg), [10.0, 20.0])
        np.testing.assert_allclose(catalog['DEC'].to_value(u.deg), [-5.0, 5.0])

        # building the catalog is not reported as a failure
        assert not any(item['color'] in ('error', 'warning')
                       for item in importer.loader_message_items)

        # only the imported entries contribute to the catalog
        imported_labels = {'1D Spectrum': ['mos_no_cat_jw00002_x1d', 'mos_no_cat_jw00003_x1d']}
        catalog = importer._build_catalog_from_input(imported_labels)
        assert list(catalog['ID']) == [102]
        assert catalog['RA'].unit == u.deg
        assert catalog['DEC'].unit == u.deg

        # no entry with both an ID and a position
        imported_labels = {'1D Spectrum': ['mos_no_cat_jw00003_x1d', 'mos_no_cat_jw00004_x1d']}
        assert importer._build_catalog_from_input(imported_labels) is None
        assert importer._build_catalog_from_input({}) is None

    @pytest.mark.parametrize('catalog_viewer', ['Source Catalog Table', 'My Catalog', None])
    def test_catalog_viewer_selection_respected(self, catalog_viewer):
        """
        The built catalog is loaded into the selected viewer: the default new
        viewer, a renamed new viewer, or (if None) no viewer at all.
        """
        ldr = self._loader_for_mos_dir()
        viewer_select = ldr.importer._obj.viewer_catalog
        assert viewer_select.create_new.selected == 'Source Catalog Table'
        if catalog_viewer is None:
            viewer_select.create_new.selected = ''
            viewer_select.selected = []
        else:
            viewer_select.new_label.value = catalog_viewer
        ldr.load()

        assert 'mos_no_cat_catalog' in [data.label for data in self.helper._app.data_collection]
        expected_viewers = {'1D Spectrum'} | ({catalog_viewer} - {None})
        assert set(self.helper.viewers.keys()) == expected_viewers
        if catalog_viewer is not None:
            assert self.helper.viewers[catalog_viewer].data_menu.data_labels_loaded == [
                'mos_no_cat_catalog']

    @pytest.mark.parametrize('build_fails', [False, True])
    def test_no_catalog_loaded(self, monkeypatch, no_source_ids_dir, build_fails):
        """
        If no catalog can be built (no source IDs) or building it fails, the spectra
        are still imported, the summary is still reported, and no (empty) catalog
        viewer is created.
        """
        if build_fails:
            def _raise(*args, **kwargs):
                raise RuntimeError('boom')
            monkeypatch.setattr(MOSImporter, '_build_catalog_from_input', _raise)

        importer = self._load(no_source_ids_dir)

        labels = [data.label for data in self.helper._app.data_collection]
        assert labels == ['no_source_ids_jw00000_x1d']
        assert list(self.helper.viewers.keys()) == ['1D Spectrum']

        texts = [item['text'] for item in importer.loader_message_items]
        assert ('Failed to build source catalog from imported data: boom' in texts) == build_fails
        assert '1 files imported.' in texts


class TestIterInputFiles:
    """
    Tests for the directory walk used to discover MOS products, all sharing one
    on-disk directory tree.
    """
    @pytest.fixture(scope='class')
    @classmethod
    def _tree(cls, tmp_path_factory):
        base = tmp_path_factory.mktemp('iter_input_files')
        outside = base / 'outside'
        outside.mkdir()
        (outside / 'linked_x1d.fits').touch()

        root = base / 'root'
        directory = root
        for level in range(1, mos._MAX_DEPTH + 3):
            directory.mkdir(parents=True, exist_ok=True)
            (directory / f'level{level}_x1d.fits').touch()
            directory = directory / f'sub{level}'

        (root / '.hidden_x1d.fits').touch()
        (root / 'unknown.xyz').touch()
        (root / 'link').symlink_to(outside, target_is_directory=True)
        return root

    def test_respects_max_depth(self, _tree):
        names = {path.name for path, _ in mos._iter_input_files(_tree)}

        within = {f'level{i}_x1d.fits' for i in range(1, mos._MAX_DEPTH + 1)}
        beyond = {f'level{i}_x1d.fits' for i in range(mos._MAX_DEPTH + 1, mos._MAX_DEPTH + 3)}
        assert within <= names
        assert not beyond & names

    def test_skips_hidden_symlinks_and_classifies(self, _tree):
        results = list(mos._iter_input_files(_tree))
        items = {path.name: ptype for path, ptype in results}

        assert '.hidden_x1d.fits' not in items
        assert 'linked_x1d.fits' not in items
        assert items['level1_x1d.fits'] == 'spectrum1d'
        assert items['unknown.xyz'] is None

        paths = [path for path, _ in results]
        assert paths == sorted(paths)


@pytest.mark.parametrize(('meta', 'preferred_key', 'matches_coord', 'expected'), [
    ({'SRCRA': 10.0, 'RA_OBJ': 20.0}, 'SRCRA', in_ra_comps, 10.0),
    # numeric strings are converted
    ({'SRCDEC': '-5.5'}, 'SRCDEC', in_dec_comps, -5.5),
    # non-numeric values are skipped in favor of the next candidate
    ({'SRCRA': 'unknown', 'RADESYS': 'ICRS', 'RA_OBJ': 20.0}, 'SRCRA', in_ra_comps, 20.0),
    # excluded words don't count as a match, even for uppercase (FITS) keys
    ({'RADIUS': 1.0}, 'SRCRA', in_ra_comps, None),
    ({'OBJECT': 'target'}, 'SRCDEC', in_dec_comps, None),
    ({}, 'SRCRA', in_ra_comps, None),
])
def test_get_meta_coord(meta, preferred_key, matches_coord, expected):
    assert MOSImporter._get_meta_coord(meta, preferred_key, matches_coord) == expected
