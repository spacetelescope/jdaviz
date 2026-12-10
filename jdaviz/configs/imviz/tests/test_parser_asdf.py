import numpy as np
import pytest
from zipfile import ZipFile
from pathlib import Path
import astropy.units as u
from astropy.utils.data import download_file
rdm = pytest.importorskip('roman_datamodels')


def test_asdf_not_rdm(deconfigged_helper, roman_level_3_asdf):
    # test support for ASDF files that look like Roman files
    # for users with or without roman_datamodels. In this case,
    # we've assigned units to the image data:
    deconfigged_helper.load(roman_level_3_asdf, format='Image')
    out_component = deconfigged_helper._app.data_collection[0].get_component('DATA')
    np.testing.assert_array_equal(roman_level_3_asdf.tree['roman']['data'], out_component.data)
    expected_unit = u.MJy / u.sr
    assert expected_unit == out_component.units


def test_asdf_via_rdm(deconfigged_helper, roman_level_3_datamodel):
    # test support for ASDF files as roman_datamodels ImageModels. In this
    # case, the data don't have units.
    deconfigged_helper.load(roman_level_3_datamodel, format='Image')
    out_component = deconfigged_helper._app.data_collection[0].get_component('DATA')
    np.testing.assert_array_equal(roman_level_3_datamodel.data, out_component.data)
