import shutil

import numpy as np
import pytest
from astropy import units as u
from astropy.io import fits
from astropy.table import QTable, Table
from specutils import Spectrum

from jdaviz.core.loaders.importers.mos import mos
from jdaviz.core.loaders.importers.mos.mos import MOSImporter
from jdaviz.utils import in_dec_comps, in_ra_comps


def _write_x1d(path, **header):
    """
    Write a tabular 1D spectrum to ``path`` with ``header`` added to the table
    extension (where JWST stores e.g. ``SOURCEID``, ``SRCRA`` and ``SRCDEC``).
    """
    table = QTable({'wavelength': np.arange(1, 11) * u.um,
                    'flux': np.arange(1, 11) * u.Jy})
    hdu = fits.table_to_hdu(table)
    hdu.header.update(header)
    fits.HDUList([fits.PrimaryHDU(), hdu]).writeto(path)


@pytest.fixture
def nirspec_mos_dir(tmp_path):
    path = tmp_path / 'processed'
    path.mkdir()

    source_ids = [12451, 21776, 23217, 23343, 47867]
    ras = np.linspace(214.9, 215.0, len(source_ids))
    decs = np.linspace(52.8, 52.9, len(source_ids))
    stems = [f'jw05019-o007_s{sid:09d}_nirspec_clear-prism' for sid in source_ids]
    for sid, ra, dec, stem in zip(source_ids, ras, decs, stems):
        metadata = {'SOURCEID': sid, 'SRCRA': ra, 'SRCDEC': dec}
        _write_x1d(path / f'{stem}_x1d.fits', **metadata)
        sci = fits.ImageHDU(np.ones((5, 10)), name='SCI')
        sci.header.update({'CTYPE1': 'WAVE', 'CUNIT1': 'um', 'CRVAL1': 1.,
                           'CDELT1': 1., 'CRPIX1': 1.,
                           'CTYPE2': 'LINEAR', 'CUNIT2': 'pix', 'CRVAL2': 1.,
                           'CDELT2': 1., 'CRPIX2': 1., 'BUNIT': 'Jy', **metadata})
        fits.HDUList([fits.PrimaryHDU(), sci]).writeto(path / f'{stem}_s2d.fits')

    return path


def test_nirspec_mos_load(deconfigged_helper, nirspec_mos_dir):
    helper = deconfigged_helper
    helper._app.state.dev_mos_loader = True
    helper.load(str(nirspec_mos_dir), format='MOS')

    dc = helper._app.data_collection
    source_ids = [12451, 21776, 23217, 23343, 47867]
    stems = [f'jw05019-o007_s{sid:09d}_nirspec_clear-prism' for sid in source_ids]
    labels_1d = [f'processed_{stem}_x1d' for stem in stems]
    labels_2d = [f'processed_{stem}_s2d' for stem in stems]
    assert set(dc.labels) == set(labels_1d + labels_2d + ['processed_catalog'])
    assert set(helper.viewers) == {'1D Spectrum', '2D Spectrum', 'Source Catalog Table'}

    catalog = dc['processed_catalog']
    assert list(catalog['ID']) == source_ids
    np.testing.assert_allclose(catalog['RA'], np.linspace(214.9, 215.0, 5))
    np.testing.assert_allclose(catalog['DEC'], np.linspace(52.8, 52.9, 5))
    assert list(catalog['Data: 1D Spectrum']) == [(label,) for label in labels_1d]
    assert list(catalog['Data: 2D Spectrum']) == [(label,) for label in labels_2d]

    table = helper._app.get_viewer('Source Catalog Table')
    assert table.data_menu.data_labels_loaded == ['processed_catalog']
    assert table.toolbar.active_tool_id == 'jdaviz:table_row_select'
    assert table.widget_table.checked == [0]
    for viewer, labels in (('1D Spectrum', labels_1d), ('2D Spectrum', labels_2d)):
        menu = helper.viewers[viewer].data_menu
        assert menu.data_labels_loaded == [labels[0]]
        assert menu.data_labels_visible == [labels[0]]

    table.widget_table.checked = [1]
    for viewer, labels in (('1D Spectrum', labels_1d), ('2D Spectrum', labels_2d)):
        assert helper.viewers[viewer].data_menu.data_labels_visible == [labels[1]]


def test_nirspec_mos_batch_load(deconfigged_helper, nirspec_mos_dir):
    helper = deconfigged_helper
    helper._app.state.dev_mos_loader = True
    with helper.batch_load():
        helper.load(str(nirspec_mos_dir), format='MOS', auto_extract_2d=True)
        assert 'processed_catalog' not in helper._app.data_collection
        assert not helper.viewers['1D Spectrum'].data_menu.data_labels_loaded

    catalog = helper._app.data_collection['processed_catalog']
    for row in range(5):
        label = f'processed_jw05019-o007_s{catalog["ID"][row]:09d}_nirspec_clear-prism'
        assert catalog['Data: 1D Spectrum'][row] == (
            f'{label}_x1d', f'{label}_s2d (auto-ext)')
        assert catalog['Data: 2D Spectrum'][row] == (f'{label}_s2d',)
    assert helper._app.get_viewer('Source Catalog Table').widget_table.checked == [0]
    for viewer in ('1D Spectrum', '2D Spectrum'):
        assert set(helper.viewers[viewer].data_menu.data_labels_visible) == set(
            catalog[f'Data: {viewer}'][0])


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
            with fits.open(path / f'jw0000{index}_x1d.fits', mode='update') as hdul:
                for hdu in hdul:
                    hdu.header['SOURCEID'] = index + 1

        # the 2D spectrum carries a spectral WCS matching the 1D spectra, so that
        # an auto-extracted spectrum is compatible with the 1D Spectrum viewer
        hdu = fits.ImageHDU(np.ones((5, 10)), name='SCI')
        hdu.header.update({'CTYPE1': 'WAVE', 'CUNIT1': 'um', 'CRVAL1': 1.0,
                           'CDELT1': 1.0, 'CRPIX1': 1.0,
                           'CTYPE2': 'LINEAR', 'CUNIT2': 'pix', 'CRVAL2': 1.0,
                           'CDELT2': 1.0, 'CRPIX2': 1.0, 'BUNIT': 'Jy', 'SOURCEID': 1})
        fits.HDUList([fits.PrimaryHDU(), hdu]).writeto(path / 'jw00000_s2d.fits')

        fits.HDUList([fits.PrimaryHDU(), fits.ImageHDU(np.ones((8, 8)), name='SCI')]
                     ).writeto(path / 'jw00000_i2d.fits')

        # a 1D array in an image product: valid FITS, but can't be imported as an image
        fits.HDUList([fits.PrimaryHDU(), fits.ImageHDU(np.ones(8), name='SCI')]
                     ).writeto(path / 'jw00001_i2d.fits')

        Table({'label': [1, 2], 'ra': [1.0, 2.0], 'dec': [1.0, 2.0]}
              ).write(path / 'jw00000_cat.ecsv')

        transposed_mos_spectrum2d_as_hdulist.writeto(path / 'transposed_s2d.fits')
        with fits.open(path / 'transposed_s2d.fits', mode='update') as hdul:
            for hdu in hdul:
                hdu.header['SOURCEID'] = 2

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

        # each product type defaults to creating its own (compatible) viewer
        assert importer.viewer_1d.create_new.selected == '1D Spectrum'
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
        assert viewers['1D Spectrum'].data_menu.data_labels_loaded == ['mosdir_jw00000_x1d']
        assert viewers['2D Spectrum'].data_menu.data_labels_loaded == ['mosdir_jw00000_s2d']
        assert viewers['Image'].data_menu.data_labels_loaded == ['mosdir_jw00000_i2d']
        assert viewers['Source Catalog Table'].data_menu.data_labels_loaded == ['mosdir_jw00000_cat']  # noqa

        table = self.helper._app.get_viewer('Source Catalog Table')
        assert table.toolbar.active_tool_id == 'jdaviz:table_row_select'
        assert table.widget_table.checked == [0]
        self._assert_visible('1D Spectrum', ['mosdir_jw00000_x1d'])
        self._assert_visible('2D Spectrum', ['mosdir_jw00000_s2d'])
        self._assert_visible('Image', ['mosdir_jw00000_i2d'])

        # the single failing file is reported inline (and in the logger history)
        messages = importer.loader_message_items
        assert [item['color'] for item in messages] == ['error', 'warning']
        assert messages[0]['text'].startswith("Failed to import 'jw00001_i2d.fits': ")
        assert messages[1]['text'] == ('1 of 7 files could not be imported '
                                       '(jw00001_i2d.fits).')

    @pytest.mark.parametrize('image_mode', ['shared', 'source', 'filter', 'pupil'])
    def test_catalog_associations(self, tmp_path, image_mode):
        path = tmp_path / 'associated'
        shutil.copytree(self.mos_dir, path)
        Table({'label': [2, 1, 3], 'ra': [2., 1., 3.], 'dec': [2., 1., 3.]}
              ).write(path / 'jw00000_cat.ecsv', overwrite=True)
        for filename, sid in [('jw00000_x1d.fits', 1), ('jw00001_x1d.fits', 2),
                              ('jw00000_s2d.fits', 1), ('transposed_s2d.fits', 1)]:
            with fits.open(path / filename, mode='update') as hdul:
                for hdu in hdul:
                    hdu.header['SOURCEID'] = sid
                    hdu.header['INSTRUME'] = 'NIRISS' if image_mode == 'pupil' else 'NIRCAM'
                    hdu.header['FILTER'] = 'GR150R' if image_mode == 'pupil' else f'F{sid}50W'
                    hdu.header['PUPIL'] = f'F{sid}50W'
        with fits.open(path / 'jw00000_i2d.fits', mode='update') as hdul:
            for hdu in hdul:
                hdu.header['INSTRUME'] = 'NIRISS' if image_mode == 'pupil' else 'NIRCAM'
                hdu.header['FILTER'] = 'GR150R' if image_mode == 'pupil' else 'F150W'
                hdu.header['PUPIL'] = 'F150W'
        if image_mode != 'shared':
            shutil.copyfile(path / 'jw00000_i2d.fits', path / 'source2_i2d.fits')
            with fits.open(path / 'source2_i2d.fits', mode='update') as hdul:
                for hdu in hdul:
                    if image_mode == 'source':
                        hdu.header['SOURCEID'] = 2
                    else:
                        hdu.header['PUPIL' if image_mode == 'pupil' else 'FILTER'] = 'F250W'

        ldr = self.helper.loaders['file']
        ldr.filepath = str(path)
        ldr.load()

        catalog = self.helper._app.data_collection['associated_jw00000_cat']
        assert list(catalog['ID']) == [2, 1, 3]
        assert list(catalog['Data: 1D Spectrum']) == [
            ('associated_jw00001_x1d',), ('associated_jw00000_x1d',), ()]
        assert list(catalog['Data: 2D Spectrum']) == [
            (), ('associated_jw00000_s2d', 'associated_transposed_s2d'), ()]
        image = 'associated_jw00000_i2d'
        assert list(catalog['Data: Image']) == (
            [(image,), (image,), (image,)] if image_mode == 'shared' else
            [('associated_source2_i2d',), (image,), ()])
        assert catalog.find_component_id('Data: Source Catalog Table') is None

    @pytest.mark.parametrize('id_column', ['id', 'source_id', None])
    def test_catalog_associations_without_source_id(self, tmp_path, id_column):
        shutil.copyfile(self.mos_dir / 'jw00000_x1d.fits', tmp_path / 'source_x1d.fits')
        columns = {'ra': [2., 1.], 'dec': [2., 1.]}
        if id_column is not None:
            columns[id_column] = ['2', '1']
        Table(columns).write(tmp_path / 'sources_cat.ecsv')
        ldr = self.helper.loaders['file']
        ldr.filepath = str(tmp_path)
        ldr.load()
        catalog = self.helper._app.data_collection[f'{tmp_path.name}_sources_cat']
        expected = [(), (f'{tmp_path.name}_source_x1d',)] if id_column else [(), ()]
        assert list(catalog['Data: 1D Spectrum']) == expected
        if id_column is None:
            assert any('No matching source ID' in message['text']
                       for message in ldr.importer._obj.loader_message_items)

    def test_multiple_catalogs_and_viewers(self, tmp_path):
        shutil.copyfile(self.mos_dir / 'jw00000_x1d.fits', tmp_path / 'source_x1d.fits')
        Table({'label': [2, 1], 'ra': [2., 1.], 'dec': [2., 1.]}).write(
            tmp_path / 'first_cat.ecsv')
        Table({'label': [1, 3], 'ra': [1., 3.], 'dec': [1., 3.]}).write(
            tmp_path / 'second_cat.ecsv')
        self.helper.load(str(self.mos_dir / 'jw00000_x1d.fits'), format='1D Spectrum')
        self.helper.new_viewers['1D Spectrum']()
        viewers = list(self.helper.viewers.keys())
        ldr = self.helper.loaders['file']
        ldr.filepath = str(tmp_path)
        importer = ldr.importer._obj
        importer.viewer_1d.selected = viewers
        importer.viewer_catalog.create_new.selected = ''
        importer.viewer_catalog.selected = []
        ldr.load()

        data_label = f'{tmp_path.name}_source_x1d'
        for filename, rows in (('first', [(), (data_label,)]),
                               ('second', [(data_label,), ()])):
            catalog = self.helper._app.data_collection[f'{tmp_path.name}_{filename}_cat']
            for viewer in viewers:
                assert list(catalog[f'Data: {viewer}']) == rows

    def test_association_uses_actual_imported_label(self, tmp_path):
        spectrum_path = tmp_path / 'sources_x1d.fits'
        shutil.copyfile(self.mos_dir / 'jw00000_x1d.fits', spectrum_path)
        # Appending an HDU resizes the file; Windows cannot safely resize mapped data.
        with fits.open(spectrum_path, mode='update', memmap=False) as hdul:
            other = hdul[1].copy()
            other.header['EXTVER'] = 2
            other.header['SOURCEID'] = 2
            hdul.append(other)
        Table({'label': [1, 2], 'ra': [1., 2.], 'dec': [1., 2.]}).write(
            tmp_path / 'sources_cat.ecsv')
        ldr = self.helper.loaders['file']
        ldr.filepath = str(tmp_path)
        ldr.load()

        catalog = self.helper._app.data_collection[f'{tmp_path.name}_sources_cat']
        labels = catalog['Data: 1D Spectrum'][0]
        assert len(labels) == 1
        assert labels[0] in self.helper._app.data_collection
        assert labels[0] != f'{tmp_path.name}_sources_x1d'
        assert catalog['Data: 1D Spectrum'][1] == ()

    def test_selecting_a_catalog_row_uses_associations(self):
        self._loader_for_mos_dir().load()
        catalog = self.helper._app.data_collection['mosdir_jw00000_cat']
        table = self.helper._app.get_viewer('Source Catalog Table')
        table.toolbar.active_tool_id = 'jdaviz:table_row_select'
        table.widget_table.checked = [1]
        for viewer in ('1D Spectrum', '2D Spectrum', 'Image'):
            labels = catalog[f'Data: {viewer}'][1]
            assert set(self.helper.viewers[viewer].data_menu.data_labels_visible) == set(labels)
        assert catalog['Data: 1D Spectrum'][0] == ('mosdir_jw00000_x1d',)

    def test_initial_selection_updates_multiple_spectrum_viewers(self):
        self.helper.load(str(self.mos_dir / 'jw00000_x1d.fits'), format='1D Spectrum')
        self.helper.new_viewers['1D Spectrum']()
        viewers = list(self.helper.viewers.keys())
        ldr = self._loader_for_mos_dir()
        ldr.importer._obj.viewer_1d.selected = viewers
        ldr.load()

        catalog = self.helper._app.data_collection['mosdir_jw00000_cat']
        for viewer in viewers:
            assert catalog[f'Data: {viewer}'][0] == ('mosdir_jw00000_x1d',)
            self._assert_visible(viewer, ['mosdir_jw00000_x1d'])

    def test_empty_catalog_does_not_select_a_row(self, tmp_path):
        shutil.copyfile(self.mos_dir / 'jw00000_x1d.fits', tmp_path / 'source_x1d.fits')
        Table(names=('label', 'ra', 'dec'), dtype=('i4', 'f8', 'f8')).write(
            tmp_path / 'sources_cat.ecsv')
        self._loader_for_mos_dir(tmp_path).load()

        table = self.helper._app.get_viewer('Source Catalog Table')
        assert table.widget_table.checked == []
        assert not self.helper.viewers['1D Spectrum'].data_menu.data_labels_loaded

    def test_show_single_layer_per_viewer(self):
        """
        Check that only a single layer is visible in each viewer.
        """
        self._loader_for_mos_dir().load()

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

        importer = self._loader_for_mos_dir(dir_path).importer._obj
        assert importer.data_label_value == 'jw01234'
        assert set(importer.data_label_suffices) == {
            '_s001_x1d', '_o001_x1d', '_s002_x1d', '_jw012345_x1d', '_other_x1d',
            # no catalog in the directory, so one is expected to be built from the input
            '_catalog'}

    def test_reimport_into_existing_viewers(self):
        """
        Re-importing a directory into the same viewers selects the first row again.
        """
        self._loader_for_mos_dir().load()

        loaded = ['mosdir_jw00000_x1d']
        assert sorted(self.helper.viewers['1D Spectrum'].data_menu.data_labels_loaded) == loaded
        self._assert_visible('1D Spectrum', ['mosdir_jw00000_x1d'])

        # import the same directory again, this time into the now-existing viewers
        ldr = self._loader_for_mos_dir()
        importer = ldr.importer._obj
        for viewer_select, viewer_label in ((importer.viewer_1d, '1D Spectrum'),
                                            (importer.viewer_2d, '2D Spectrum'),
                                            (importer.viewer_image, 'Image'),
                                            (importer.viewer_catalog, 'Source Catalog Table')):
            viewer_select.create_new.selected = ''
            viewer_select.selected = [viewer_label]
        ldr.load()

        assert sorted(self.helper.viewers['1D Spectrum'].data_menu.data_labels_loaded) == loaded
        self._assert_visible('1D Spectrum', ['mosdir_jw00000_x1d'])
        self._assert_visible('2D Spectrum', ['mosdir_jw00000_s2d'])
        self._assert_visible('Image', ['mosdir_jw00000_i2d'])

    def test_first_row_replaces_preexisting_viewer_data(self):
        """
        Selecting the first row applies the normal row-link viewer replacement.
        """
        self.helper.load(Spectrum(flux=np.arange(1, 11) * u.Jy,
                                  spectral_axis=np.arange(1, 11) * u.um),
                         format='1D Spectrum', data_label='preexisting')
        self._assert_visible('1D Spectrum', ['preexisting'])

        ldr = self._loader_for_mos_dir()
        importer = ldr.importer._obj
        importer.viewer_1d.create_new.selected = ''
        importer.viewer_1d.selected = ['1D Spectrum']
        ldr.load()

        self._assert_visible('1D Spectrum', ['mosdir_jw00000_x1d'])
        assert 'preexisting' in self.helper._app.data_collection

    def test_auto_extract_2d(self):
        ldr = self._loader_for_mos_dir()
        importer = ldr.importer._obj
        importer.auto_extract_2d = True

        ldr.load()

        labels = [data.label for data in self.helper._app.data_collection]
        assert set(labels) == {'mosdir_jw00000_cat', 'mosdir_jw00000_i2d',
                               'mosdir_jw00000_x1d', 'mosdir_jw00001_x1d',
                               'mosdir_jw00000_s2d', 'mosdir_jw00000_s2d (auto-ext)',
                               'mosdir_transposed_s2d', 'mosdir_transposed_s2d (auto-ext)'}

        spectrum_1d_menu = self.helper.viewers['1D Spectrum'].data_menu
        assert set(spectrum_1d_menu.data_labels_loaded) == {'mosdir_jw00000_x1d',
                                                            'mosdir_jw00000_s2d (auto-ext)'}
        self._assert_visible('1D Spectrum', ['mosdir_jw00000_x1d',
                                             'mosdir_jw00000_s2d (auto-ext)'])
        catalog = self.helper._app.data_collection['mosdir_jw00000_cat']
        assert list(catalog['Data: 1D Spectrum']) == [
            ('mosdir_jw00000_x1d', 'mosdir_jw00000_s2d (auto-ext)'),
            ('mosdir_jw00001_x1d', 'mosdir_transposed_s2d (auto-ext)')]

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

    def test_import_inside_batch_defers_selection(self):
        ldr = self._loader_for_mos_dir()
        ldr.importer._obj.auto_extract_2d = True
        with self.helper.batch_load():
            ldr.load()
            assert not self.helper.viewers['1D Spectrum'].data_menu.data_labels_loaded
            assert 'mosdir_jw00000_s2d (auto-ext)' in self.helper._app.data_collection
        catalog = self.helper._app.data_collection['mosdir_jw00000_cat']
        assert catalog['Data: 1D Spectrum'][0] == (
            'mosdir_jw00000_x1d', 'mosdir_jw00000_s2d (auto-ext)')
        assert self.helper._app.get_viewer('Source Catalog Table').widget_table.checked == [0]
        self._assert_visible('1D Spectrum', list(catalog['Data: 1D Spectrum'][0]))

    def test_failed_extraction_does_not_associate_previous_result(self, tmp_path):
        ldr = self._loader_for_mos_dir()
        ldr.importer._obj.auto_extract_2d = True
        ldr.load()

        path = tmp_path / 'mosdir'
        shutil.copytree(self.mos_dir, path)
        # An entirely masked spectrum cannot be extracted.
        with fits.open(path / 'transposed_s2d.fits', mode='update') as hdul:
            for hdu in hdul[1:]:
                hdu.data[:] = np.nan

        ldr = self._loader_for_mos_dir(path)
        ldr.importer.data_label = 'mosdir'
        ldr.importer._obj.auto_extract_2d = True
        ldr.load()

        catalog = self.helper._app.data_collection['mosdir_jw00000_cat']
        assert catalog['Data: 1D Spectrum'][1] == ('mosdir_jw00001_x1d',)
        assert 'mosdir_transposed_s2d (auto-ext)' in self.helper._app.data_collection
        assert any('Automatic spectrum extraction failed' in msg['text']
                   for msg in self.helper.plugins['Logger'].history)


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
        _write_x1d(path / 'jw00000_x1d.fits', SOURCEID=101, SRCRA=10.0, SRCDEC=-5.0)
        _write_x1d(path / 'jw00001_x1d.fits', SOURCEID=101, SRCRA=10.0, SRCDEC=-5.0)
        # without SRCRA/SRCDEC, fall back on other RA/Dec-like keywords, skipping
        # any without numeric values
        _write_x1d(path / 'jw00002_x1d.fits', SOURCEID=102, RADESYS='ICRS',
                   RA_OBJ=20.0, DEC_OBJ=5.0)
        # sources without a position or ID won't be placed in the catalog
        _write_x1d(path / 'jw00003_x1d.fits', SOURCEID=103)
        _write_x1d(path / 'jw00004_x1d.fits', SRCRA=30.0, SRCDEC=15.0)
        return path

    def test_catalog_built_from_metadata(self):
        ldr = self._loader_for_mos_dir()
        importer = ldr.importer._obj
        ldr.load()
        assert importer.data_label_suffices[-1] == '_catalog'

        dc = self.helper._app.data_collection
        catalog = dc['mos_no_cat_catalog'].get_object(QTable)
        assert list(catalog['ID']) == [101, 102]
        np.testing.assert_allclose(catalog['RA'].to_value(u.deg), [10.0, 20.0])
        np.testing.assert_allclose(catalog['DEC'].to_value(u.deg), [-5.0, 5.0])

        # building the catalog doesn't result in an error
        assert not any(item['color'] == 'error'
                       for item in importer.loader_message_items)

        catalog_data = dc['mos_no_cat_catalog']
        assert list(catalog_data['Data: 1D Spectrum']) == [
            ('mos_no_cat_jw00000_x1d', 'mos_no_cat_jw00001_x1d'),
            ('mos_no_cat_jw00002_x1d',)]
        assert any('No matching source ID' in item['text']
                   for item in importer.loader_message_items)

        # only the imported entries contribute to the catalog
        catalog = importer._build_catalog_from_input(
            {'1D Spectrum': [dc['mos_no_cat_jw00002_x1d'], dc['mos_no_cat_jw00003_x1d']]})
        assert list(catalog['ID']) == [102]

    @pytest.mark.parametrize('catalog_viewer', ['Source Catalog Table', 'My Catalog', None])
    def test_catalog_viewer_selection_respected(self, catalog_viewer):
        """
        The built catalog is loaded into the selected viewer, the default new
        viewer, a renamed new viewer, or no viewer at all.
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
            assert self.helper._app.get_viewer(catalog_viewer).widget_table.checked == [0]
        else:
            assert not self.helper.viewers['1D Spectrum'].data_menu.data_labels_loaded
        catalog = self.helper._app.data_collection['mos_no_cat_catalog']
        assert catalog['Data: 1D Spectrum'][0] == (
            'mos_no_cat_jw00000_x1d', 'mos_no_cat_jw00001_x1d')

    def test_generated_catalog_without_spectrum_viewer(self):
        ldr = self._loader_for_mos_dir()
        ldr.importer._obj.viewer_1d.create_new.selected = ''
        ldr.importer._obj.viewer_1d.selected = []
        ldr.load()
        assert self.helper._app.data_collection['mos_no_cat_catalog'].size == 2
        assert self.helper._app.get_viewer('Source Catalog Table').widget_table.checked == [0]
        assert list(self.helper.viewers) == ['Source Catalog Table']

    @pytest.mark.parametrize('build_fails', [False, True])
    def test_no_catalog_loaded(self, monkeypatch, tmp_path, build_fails):
        """
        If no catalog can be built (no source IDs) or building it fails, the spectra
        are still imported, the summary is still reported, and no (empty) catalog
        viewer is created.
        """
        no_source_ids_dir = tmp_path / 'no_source_ids'
        no_source_ids_dir.mkdir()
        _write_x1d(no_source_ids_dir / 'jw00000_x1d.fits', SRCRA=10.0, SRCDEC=-5.0)

        if build_fails:
            def _raise(*args, **kwargs):
                raise RuntimeError('boom')
            monkeypatch.setattr(MOSImporter, '_build_catalog_from_input', _raise)

        ldr = self._loader_for_mos_dir(no_source_ids_dir)
        importer = ldr.importer._obj
        ldr.load()

        labels = [data.label for data in self.helper._app.data_collection]
        assert labels == ['no_source_ids_jw00000_x1d']
        assert list(self.helper.viewers.keys()) == ['1D Spectrum']
        assert not self.helper.viewers['1D Spectrum'].data_menu.data_labels_loaded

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


def test_get_meta_coord():
    # Test that preferred key takes priority over fallbacks
    assert MOSImporter._get_meta_coord(
        {'SRCRA': 10.0, 'RA_OBJ': 20.0}, 'SRCRA', in_ra_comps) == 10.0

    # Test that numeric strings are converted to float
    assert MOSImporter._get_meta_coord(
        {'SRCDEC': '-5.5'}, 'SRCDEC', in_dec_comps) == -5.5

    # Test that non-numeric values are skipped in favor of fallback candidates
    assert MOSImporter._get_meta_coord(
        {'SRCRA': 'unknown', 'RA_OBJ': 20.0}, 'SRCRA', in_ra_comps) == 20.0

    # Test that None is returned when no suitable value exists
    assert MOSImporter._get_meta_coord({}, 'SRCRA', in_ra_comps) is None
