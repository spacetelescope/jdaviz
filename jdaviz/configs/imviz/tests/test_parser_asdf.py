import numpy as np
import pytest

import astropy.units as u

rdm = pytest.importorskip("roman_datamodels")

from jdaviz.configs.imviz.plugins.parsers import HAS_ROMAN_DATAMODELS


@pytest.mark.skipif(not HAS_ROMAN_DATAMODELS, reason="roman_datamodels is not installed")
def test_asdf_not_rdm(deconfigged_helper, roman_level_3_asdf):
    # test support for ASDF files that look like Roman files
    # for users with or without roman_datamodels. In this case,
    # we've assigned units to the image data:
    deconfigged_helper.load(roman_level_3_asdf, format='Image')
    out_component = deconfigged_helper._app.data_collection[0].get_component('DATA')
    np.testing.assert_array_equal(roman_level_3_asdf.tree['roman']['data'], out_component.data)

    nested_keys = ['roman', 'data', 'unit']
    traverse_schema = roman_level_3_asdf.schema_info('unit')

    for key in nested_keys:
        traverse_schema = traverse_schema.get(key, {})

    extension_unit = getattr(traverse_schema, 'info', '')
    unit = u.Unit(extension_unit)

    assert str(unit) == out_component.units


@pytest.mark.skipif(not HAS_ROMAN_DATAMODELS, reason="roman_datamodels is not installed")
def test_asdf_via_rdm(deconfigged_helper, roman_level_3_datamodel):
    # test support for ASDF files as roman_datamodels ImageModels. In this
    # case, the data don't have units.
    deconfigged_helper.load(roman_level_3_datamodel, format='Image')
    out_component = deconfigged_helper._app.data_collection[0].get_component('DATA')
    np.testing.assert_array_equal(roman_level_3_datamodel.data, out_component.data)
