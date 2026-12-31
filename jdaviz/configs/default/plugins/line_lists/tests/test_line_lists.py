import numpy as np
from numpy.testing import assert_allclose
import pytest

import astropy.units as u
from astropy.table import QTable
from specutils import Spectrum

from jdaviz.core.marks import SpectralLine
from jdaviz.core.linelists import get_available_linelists
from jdaviz.core.linelists import get_linelist_metadata


# two-argument Table.loc is deprecated as of Astropy 7.2. Syntax update will be needed
# and is as below:
# Table.loc_indices.with_index(...):
# https://docs.astropy.org/en/latest/whatsnew/7.2.html
@pytest.mark.filterwarnings('ignore:Calling `Table\\.loc/iloc/loc_indices\\[index_id, item\\]`.*:astropy.utils.exceptions.AstropyDeprecationWarning')  # noqa
class TestLineLists:
    def test_line_lists(self, specviz_helper):
        spec = Spectrum(flux=np.random.rand(100)*u.Jy,
                        spectral_axis=np.arange(6000, 7000, 10)*u.AA)
        specviz_helper.load_data(spec)

        lt = QTable()
        lt['linename'] = ['O III', 'Halpha']
        lt['rest'] = [0, 6563]*u.AA
        with pytest.raises(ValueError, match='all rest values must be positive'):
            specviz_helper.load_line_list(lt)

        lt = QTable()
        lt['linename'] = ['O III', 'Halpha']
        lt['rest'] = [5007, 6563]*u.AA
        specviz_helper.load_line_list(lt)

        assert len(specviz_helper.spectral_lines) == 2
        assert specviz_helper.spectral_lines.loc["linename", "Halpha"]["listname"] == "Custom"
        assert np.all(specviz_helper.spectral_lines["show"])
        assert specviz_helper.plugins['Line Lists']._obj.rs_enabled is True

        specviz_helper.erase_spectral_lines()
        assert np.all(specviz_helper.spectral_lines["show"] == False)  # noqa
        assert specviz_helper.plugins['Line Lists']._obj.rs_enabled is False

        specviz_helper.plot_spectral_lines("Halpha")
        specviz_helper.plot_spectral_lines("O III 5007.0")

        assert np.all(specviz_helper.spectral_lines["show"])

        assert (
            specviz_helper.plugins["Line Lists"]._obj.list_contents["Custom"]["medium"]
            == "Unknown (Custom)"
        )

    def test_redshift(self, specviz_helper, spectrum1d):
        # Also test that plugin is disabled before data is loaded.
        ll_plugin = specviz_helper.plugins['Line Lists']._obj
        assert ll_plugin.disabled_msg

        label = "Test 1D Spectrum"
        specviz_helper.load_data(spectrum1d, data_label=label)

        assert not ll_plugin.disabled_msg

        lt = QTable()
        lt['linename'] = ['O III', 'Halpha']
        lt['rest'] = [5007, 6563]*u.AA
        lt['redshift'] = u.Quantity(0.046)
        lt['listname'] = 'Test List'
        with pytest.warns(UserWarning, match='per line/list redshifts not supported, use viz.set_redshift'):  # noqa
            specviz_helper.load_line_list(lt)

        # open the plugin so that all updates run
        ll_plugin.plugin_opened = True
        line = ll_plugin.list_contents['Test List']['lines'][0]
        assert_allclose(line['obs'], line['rest'])
        # test API access
        specviz_helper.set_redshift(0.01)
        specviz_helper.set_redshift_slider_bounds(range=0.5, step=0.01)
        specviz_helper.set_redshift_slider_bounds(range='auto', step='auto')

        # test plugin
        ll_plugin.rs_redshift = 0.1
        assert ll_plugin.rs_rv == 28487.06614479641

        ll_plugin.rs_rv = 30000
        assert ll_plugin.rs_redshift == 0.10561890816244568

        # https://github.com/spacetelescope/jdaviz/issues/1692
        # adding new data entry from a plugin should not reset redshift
        specviz_helper.plugins['Gaussian Smooth'].smooth()
        assert ll_plugin.rs_redshift == 0.10561890816244568

        # test that setting observed wavelength works
        ll_plugin.vue_change_line_obs({'list_name': 'Test List',
                                       'line_ind': 0,
                                       'obs_new': 5508})
        assert_allclose(line['obs'], 5508)
        assert ll_plugin.rs_redshift == 0.10005991611743559

        # https://github.com/spacetelescope/jdaviz/issues/1168
        ll_plugin.vue_set_identify(('Test List', line, 0))
        ll_plugin.vue_remove_list('Test List')
        assert ll_plugin.spectrum_viewer.spectral_lines is None
        assert ll_plugin.identify_label == ''

    @pytest.mark.parametrize("display_unit", ["nm", "Hz"])
    @pytest.mark.parametrize("single_line", [False, True])
    def test_plot_line_after_display_unit_change(self, specviz_helper, display_unit, single_line):
        rest = 6563 * u.AA
        specviz_helper.load_data(Spectrum(flux=np.ones(100) * u.Jy,
                                          spectral_axis=np.arange(6000, 7000, 10) * u.AA))
        specviz_helper.load_line_list(QTable({'linename': ['Halpha'], 'rest': [rest.value] * u.AA}))
        specviz_helper.erase_spectral_lines()
        specviz_helper.plugins['Unit Conversion'].spectral_unit.selected = display_unit
        specviz_helper.plot_spectral_lines('Halpha' if single_line else None,
                                           global_redshift=0.01)

        viewer = specviz_helper._app.get_viewer(
            specviz_helper._default_spectrum_viewer_reference_name)
        marks = [mark for mark in viewer.figure.marks if isinstance(mark, SpectralLine)]
        assert len(marks) == 1
        mark = marks[0]
        assert mark.xunit == u.Unit(display_unit)
        assert_allclose(mark.rest_value, rest.to_value(display_unit, equivalencies=u.spectral()))
        expected = (rest * 1.01).to_value(display_unit, equivalencies=u.spectral())
        assert_allclose(mark.x, [expected, expected])

        mark.redshift = 0.02
        expected = (rest * 1.02).to_value(display_unit, equivalencies=u.spectral())
        assert_allclose(mark.x, [expected, expected])

    def test_load_available_preset_lists(self, specviz_helper, spectrum1d):
        """ Loads sample preset line lists and checks the medium requirement """
        label = "Test 1D Spectrum"
        specviz_helper.load_data(spectrum1d, data_label=label)

        # Check to make sure we got our line lists
        available_linelists = get_available_linelists()
        assert len(available_linelists) > 0

        # Load a sample of line lists to verify functionality (loading all can be expensive)
        sample_size = min(5, len(available_linelists))
        sample_linelists = available_linelists[:sample_size]

        for linelist in sample_linelists:
            specviz_helper.plugins['Line Lists']._obj.vue_list_selected(linelist)
            specviz_helper.plugins['Line Lists']._obj.vue_load_list(linelist)

        # Check that we loaded the sample lists (+1 because of the Custom list)
        assert (
            len(specviz_helper.plugins['Line Lists']._obj.list_contents.keys()) ==
            sample_size + 1
        )

        # Verify sample line lists have "medium" info
        for list in specviz_helper.plugins['Line Lists']._obj.list_contents.values():  # noqa
            assert 'medium' in list

        # Additionally, verify ALL available line lists have metadata (without loading them)
        # This is much faster and ensures metadata quality across all lists
        metadata = get_linelist_metadata()
        for linelist in available_linelists:
            assert 'medium' in metadata[linelist], \
                f"Line list '{linelist}' missing 'medium' metadata"

    def test_line_identify(self, specviz_helper, spectrum1d):
        specviz_helper.load_data(spectrum1d)

        lt = QTable()
        lt['linename'] = ['O III', 'Halpha']
        lt['rest'] = [5007, 6563]*u.AA
        lt['listname'] = 'Test List'
        specviz_helper.load_line_list(lt)

        ll_plugin = specviz_helper._app.get_tray_item_from_name('g-line-list')
        line = ll_plugin.list_contents['Test List']['lines'][0]
        assert line.get('identify', False) is False
        ll_plugin.vue_set_identify(('Test List', line, 0))
        assert line.get('identify', False) is True

        ll_plugin.vue_change_visible(('Test List', line, 0))
        assert line.get('show') is False
        assert line.get('identify', False) is False

    def test_global_redshift_applied(self, specviz_helper, spectrum1d):
        specviz_helper.load_data(spectrum1d)

        # Create a table with redshift included
        lt = QTable({'linename': ['O III', 'Halpha'],
                     'rest': [5007, 6563] * u.AA,
                     'redshift': u.Quantity([0, 0])})

        with pytest.warns(UserWarning, match='per line/list redshifts not supported, use viz.set_redshift'):  # noqa
            specviz_helper.load_line_list(lt)

        # Load a line, and apply redshift globally
        specviz_helper.plot_spectral_lines("Halpha")
        specviz_helper.set_redshift(0.01)
        # Load second line, redshift should also be applied to it
        specviz_helper.plot_spectral_lines("O III")

        viewer_lines = [mark for mark in specviz_helper._app.get_viewer(
            specviz_helper._default_spectrum_viewer_reference_name).figure.marks
            if isinstance(mark, SpectralLine)]

        assert np.allclose([line.redshift for line in viewer_lines], 0.01)

    def test_global_redshift_applied_to_all(self, specviz_helper, spectrum1d):
        specviz_helper.load_data(spectrum1d)

        # Create a table with redshift included
        lt = QTable({'linename': ['O III', 'Halpha', 'O I'],
                     'rest': [5007, 6563, 6300] * u.AA,
                     'redshift': u.Quantity([0, 0, 0])})

        with pytest.warns(UserWarning, match='per line/list redshifts not supported, use viz.set_redshift'):  # noqa
            specviz_helper.load_line_list(lt)

        # Load a line, so we can apply redshift
        specviz_helper.plot_spectral_lines("Halpha")
        global_redshift = 0.01
        specviz_helper.set_redshift(global_redshift)
        # Load remaining lines
        specviz_helper.plot_spectral_lines(global_redshift)

        viewer_lines = [mark for mark in specviz_helper._app.get_viewer(
            specviz_helper._default_spectrum_viewer_reference_name).figure.marks
            if isinstance(mark, SpectralLine)]

        assert np.allclose([line.redshift for line in viewer_lines], 0.01)

    @pytest.mark.parametrize("helper_name", ['specviz_helper', 'deconfigged_helper'])
    def test_import_line_list_generic_helper(self, helper_name, spectrum1d, request):
        """Test importing line lists works with both specviz and deconfigged helpers"""
        helper = request.getfixturevalue(helper_name)

        if helper_name == 'specviz_helper':
            helper.load_data(spectrum1d, data_label='Test Spectrum')
        else:
            # For deconfigged, load data and create a viewer
            helper.load(spectrum1d, format='1D Spectrum', data_label='Test Spectrum')

        # Set redshift, make sure it is globally applied
        helper.set_redshift(0.1)
        ll_plugin = helper.plugins['Line Lists']._obj
        assert ll_plugin.rs_redshift == 0.1

        # Create a line list table with metadata
        lt = QTable()
        lt['linename'] = ['O III', 'H-alpha', 'H-beta']
        lt['rest'] = [5007, 6563, 4861] * u.AA
        lt['listname'] = 'Test Lines'
        lt.meta['medium'] = 'Vacuum'

        # Test loading the line list
        helper.load(lt, format='Line List')

        # Verify lines were loaded
        assert helper.spectral_lines is not None
        assert len(helper.spectral_lines) == 3
        assert 'Test Lines' in helper.spectral_lines['listname']

        # Verify plugin internals
        assert 'Test Lines' in ll_plugin.loaded_lists
        assert len(ll_plugin.list_contents['Test Lines']['lines']) == 3
        assert ll_plugin.list_contents['Test Lines']['medium'] == 'Vacuum'

        # Verify individual line lookups in spectral_lines table
        line_oiii = helper.spectral_lines.loc["linename", "O III"]
        assert line_oiii["listname"] == "Test Lines"
        line_halpha = helper.spectral_lines.loc["linename", "H-alpha"]
        assert line_halpha["listname"] == "Test Lines"
        line_hbeta = helper.spectral_lines.loc["linename", "H-beta"]
        assert line_hbeta["listname"] == "Test Lines"

        # Test plotting lines
        helper.plot_spectral_lines('O III 5007.0')

        # Verify that lines were plotted at the correct observed wavelength
        if hasattr(helper, '_default_spectrum_viewer_reference_name'):
            viewer_lines = [mark for mark in helper._app.get_viewer(
                            helper._default_spectrum_viewer_reference_name).figure.marks
                            if isinstance(mark, SpectralLine)]
        else:
            viewer_lines = [mark for mark in helper._app.get_viewer('1D Spectrum').figure.marks
                            if isinstance(mark, SpectralLine)]
        assert np.all([line.redshift == 0.1 for line in viewer_lines])

        # Test erasing lines
        helper.erase_spectral_lines()
        assert np.all(helper.spectral_lines["show"] == False)  # noqa
