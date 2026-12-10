import pytest
from zipfile import ZipFile
from pathlib import Path
from gwcs import WCS as GWCS
import astropy.units as u
from astropy.utils.data import download_file
rdm = pytest.importorskip('roman_datamodels')


@pytest.mark.parametrize(
    ('ext_list', 'n_dc'),
    [(None, 1),
     ('data', 1),
     (['data', 'var_poisson'], 2)])
def test_roman_wfi_ext_options(deconfigged_helper, roman_level_3_datamodel, ext_list, n_dc):
    deconfigged_helper.load(
        roman_level_3_datamodel,
        format='Image',
        data_label='roman_wfi_image_model',
        extension=ext_list
    )
    dc = deconfigged_helper._app.data_collection
    assert len(dc) == n_dc

    if ext_list == '*':
        ext_list = ('data', 'dq', 'err', 'var_poisson', 'var_rnoise')
    elif isinstance(ext_list, str):
        ext_list = (ext_list, )
    elif ext_list is None:
        ext_list = ('data', )

    for data, ext in zip(dc, ext_list):
        if ext != 'data':
            assert data.label == f'roman_wfi_image_model[{ext}]'
        assert data.shape == (5000, 5000)  # ny, nx
        assert isinstance(data.coords, GWCS)


@pytest.mark.remote_data
@pytest.mark.usefixtures('_jail')
class TestRomanUnits:

    @pytest.fixture(scope="class", autouse=True)
    @classmethod
    def setup_data(cls):
        url = 'https://stsci.box.com/shared/static/uqhz8d8620nsi62j1bn0cabwl7rykdd9.zip'
        fn = download_file(url)
        tmp_path = Path('.')
        with ZipFile(fn, 'r') as sample_data_zip:
            sample_data_zip.extractall(tmp_path)

        directory = tmp_path / 'test-roman-uncal-cal'
        cal_path = directory / 'r0106001001001004001_0001_wfi01_f146_cal.asdf'
        coadd_path = directory / 'r01060_p_v01001001001001_048m38x31y55_f213_coadd.asdf'

        # test against real commissioning data. we omit an example for uncal
        # because the large files (0.5 GB uncompressed) are slow to download
        cls.real_data = dict(
            cal=rdm.open(cal_path),
            coadd=rdm.open(coadd_path)
        )

        # test against synthetic datamodels, which have incomplete
        # metadata and non-standard array shapes
        cls.fake_data = dict(
            uncal=rdm.datamodels.ScienceRawModel.create_fake_data(),
            cal=rdm.datamodels.ImageModel.create_fake_data(),
            coadd=rdm.datamodels.MosaicModel.create_fake_data()
        )

    def get_data_component_unit(self, deconfigged_helper):
        glue_data = deconfigged_helper._app.data_collection[0]
        data_component = glue_data.components[-1]
        unit_string = glue_data.get_component(data_component).units
        return u.Unit(unit_string)

    @pytest.mark.parametrize(
            'datamodel_source, extension, cal_step_flux, expected_unit',
            (
                ['real_data', 'data', None, u.DN / u.s],
                ['real_data', 'var_poisson', None, (u.DN / u.s) ** 2],
                ['fake_data', 'data', 'INCOMPLETE', u.DN / u.s],
                ['fake_data', 'var_poisson', 'INCOMPLETE', (u.DN / u.s) ** 2],
                ['fake_data', 'data', 'COMPLETE', u.MJy / u.sr],
                ['fake_data', 'var_poisson', 'COMPLETE', (u.MJy / u.sr) ** 2],
            )
    )
    def test_cal(
        self, deconfigged_helper, datamodel_source, extension, cal_step_flux, expected_unit
    ):
        source = getattr(self, datamodel_source)
        datamodel = source['cal']
        if cal_step_flux is not None:
            datamodel.meta['cal_step'] = dict(flux=cal_step_flux)
        deconfigged_helper.load(datamodel, loader='object', format='Image', extension=extension)
        unit_found = self.get_data_component_unit(deconfigged_helper)

        assert unit_found == expected_unit

    @pytest.mark.parametrize(
            'datamodel_source, extension, expected_unit',
            (
                ['real_data', 'data', u.MJy / u.sr],
                ['real_data', 'var_poisson', (u.MJy / u.sr) ** 2],
                ['fake_data', 'data', u.MJy / u.sr],
                ['fake_data', 'var_poisson', (u.MJy / u.sr) ** 2],
            )
    )
    def test_coadd(self, deconfigged_helper, datamodel_source, extension, expected_unit):
        source = getattr(self, datamodel_source)
        datamodel = source['coadd']
        deconfigged_helper.load(datamodel, loader='object', format='Image', extension=extension)
        unit_found = self.get_data_component_unit(deconfigged_helper)

        assert unit_found == expected_unit

    def test_uncal(self, deconfigged_helper):
        datamodel = self.fake_data['uncal']
        deconfigged_helper.load(datamodel, loader='object', format='Ramp')
        unit_found = self.get_data_component_unit(deconfigged_helper)

        assert unit_found == u.DN
