import astropy.units as u
import numpy as np
from astropy.table import QTable
from glue_jupyter.bqplot.common.line_layers import BqplotVerticalLineLayerArtist
from numpy.testing import assert_allclose

from jdaviz.core.events import NewViewerMessage
from jdaviz.configs.specviz.plugins.viewers import Spectrum1DViewer


def test_spectral_lines_relevancy(deconfigged_helper, spectrum1d, image_nddata_wcs):

    deconfigged_helper._app.state.dev_spectral_lines = True

    # 'plugins' dict only exposes relevant plugins, so fetch from tray directly
    plugin = deconfigged_helper._app.get_tray_item_from_name('g-spectral-lines')

    # no spectrum viewer yet, plugin should be irrelevant and not in the API
    assert plugin.irrelevant_msg != ''
    assert 'Spectral Lines' not in deconfigged_helper.plugins

    # load a spectrum (creates the 1D Spectrum viewer), plugin should be relevant
    deconfigged_helper.load(spectrum1d, format='1D Spectrum', data_label='my_spec')
    assert plugin.irrelevant_msg == ''
    assert 'Spectral Lines' in deconfigged_helper.plugins

    # remove the spectrum, plugin should be irrelevant again
    deconfigged_helper._app.data_item_remove('my_spec')
    assert plugin.irrelevant_msg != ''
    assert 'Spectral Lines' not in deconfigged_helper.plugins

    # loading a non-spectrum (image) should not make the plugin relevant
    deconfigged_helper.load(image_nddata_wcs, format='Image', data_label='my_image')
    assert plugin.irrelevant_msg != ''
    assert 'Spectral Lines' not in deconfigged_helper.plugins


def test_spectral_lines_relevancy_table_viewer(deconfigged_helper):

    deconfigged_helper._app.state.dev_spectral_lines = True

    plugin = deconfigged_helper._app.get_tray_item_from_name('g-spectral-lines')

    # no viewers at all yet, plugin should be irrelevant
    assert plugin.irrelevant_msg != ''

    # load a line list into a table viewer (no spectrum viewer involved)
    ldr = deconfigged_helper.loaders['object']
    ldr.object = QTable({'wavelength': [6562.8, 7000.0] * u.AA, 'name': ['Ha', 'line2']})
    ldr.format = 'Spectral Lines'
    importer = ldr.importer
    importer.viewer.create_new = 'Spectral Line Table'
    importer()

    # a spectral line listtable viewer showing should make the plugin relevant
    assert 'Spectral Line Table' in deconfigged_helper.viewers
    assert plugin.irrelevant_msg == ''

    # removing the table viewer's data should make it irrelevant again
    deconfigged_helper._app.data_item_remove(deconfigged_helper._app.data_collection[0].label)
    assert plugin.irrelevant_msg != ''


def test_spectral_lines_uses_loader_linename_col(deconfigged_helper, spectrum1d):
    """
    component_lines should read line names from the column set in
    ``_jdaviz_loader_linename_col``, so they're displayed in the UI."""

    deconfigged_helper._app.state.dev_spectral_lines = True
    deconfigged_helper.load(spectrum1d, format='1D Spectrum', data_label='my_spec')
    plugin = deconfigged_helper._app.get_tray_item_from_name('g-spectral-lines')

    rest_wav = np.array([6562.8, 7000.0])
    ldr = deconfigged_helper.loaders['object']
    ldr.object = QTable({'wavelength': rest_wav * u.AA,
                         'designation': ['Ha', 'line2']})
    ldr.format = 'Spectral Lines'
    importer = ldr.importer

    # not auto-detected as the line-name column since it doesn't match any
    # of the known naming patterns
    assert importer._obj.linename_selected == '---'
    importer._obj.linename_selected = 'designation'
    importer()

    line_data = deconfigged_helper._app.data_collection[plugin.line_table]
    assert line_data.meta['_jdaviz_loader_linename_col'] == 'designation'


def test_spectral_lines_components(deconfigged_helper, spectrum1d):

    deconfigged_helper._app.state.dev_spectral_lines = True

    # load a spectrum1d that spans 6000-8000 angstrom
    deconfigged_helper.load(spectrum1d, format='1D Spectrum', data_label='my_spec')

    # 'plugins' dict only exposes relevant plugins, so fetch from tray directly
    plugin = deconfigged_helper._app.get_tray_item_from_name('g-spectral-lines')

    # import a line list with lines in range of the loaded spectrum
    rest_wav = np.array([6562.8, 7000.0])
    ldr = deconfigged_helper.loaders['object']
    ldr.object = QTable({'wavelength': rest_wav * u.AA, 'name': ['Ha', 'line2']})
    ldr.format = 'Spectral Lines'
    importer = ldr.importer
    importer.col_other = ['name']
    importer()

    # plugin picked up the table and added a column for the default component
    assert plugin.line_table != ''
    line_data = deconfigged_helper._app.data_collection[plugin.line_table]

    # and that it is correctly listed as a plugin-managed component column
    assert '_jdaviz_plugin_component_column' in line_data.meta
    assert 'observed wavelength:default' in line_data.meta['_jdaviz_plugin_component_column']

    # line names are read from the column recorded by the loader in meta
    assert line_data.meta['_jdaviz_loader_linename_col'] == 'name'

    def col(component_lbl):
        cid = plugin._get_data_component_id(line_data,
                                            f'observed wavelength:{component_lbl}')
        assert cid is not None
        return line_data[cid]

    def component_lines_field(field):
        return [line[field] for line in plugin.component_lines]

    assert plugin.component_selected == 'default'
    assert_allclose(col('default'), rest_wav)

    # component_lines reflects the names/rest/observed wavelengths of the
    # currently selected component, all initially visible
    assert component_lines_field('linename') == ['Ha', 'line2']
    assert_allclose(component_lines_field('rest'), rest_wav)
    assert_allclose(component_lines_field('obs'), rest_wav)
    assert component_lines_field('show') == [True, True]
    # a new component gets its own column, initially unshifted (z=0)
    plugin.component.add_choice('second')
    assert plugin.component_selected == 'second'
    assert plugin.redshift == 0
    assert_allclose(col('second'), rest_wav)
    assert_allclose(component_lines_field('obs'), rest_wav)

    # and that it is correctly listed as a plugin-managed component column
    assert 'observed wavelength:second' in line_data.meta['_jdaviz_plugin_component_column']

    # adjusting the redshift updates only the selected component's column
    # and its entries in component_lines
    plugin.redshift = 0.1
    assert_allclose(col('second'), rest_wav * 1.1)
    assert_allclose(col('default'), rest_wav)
    assert_allclose(component_lines_field('obs'), rest_wav * 1.1)
    assert_allclose(component_lines_field('rest'), rest_wav)

    # The slider offsets the selected component's current redshift; releasing
    # it rebases the slider without changing the selected value.
    assert_allclose(plugin.redshift_slider_half_range, 0.1)
    plugin.redshift_slider = 0.05
    assert_allclose(plugin.redshift, 0.15)
    assert_allclose(col('second'), rest_wav * 1.15)
    plugin.vue_slider_reset()
    assert plugin.redshift_slider == 0
    assert_allclose(plugin.redshift, 0.15)
    assert_allclose(plugin.redshift_slider_half_range, 0.1)

    # Numeric edits reset the slider offset and become its new baseline.
    plugin.redshift = 0.2
    assert plugin.redshift_slider == 0
    plugin.redshift_slider = -0.02
    assert_allclose(plugin.redshift, 0.18)
    assert_allclose(col('second'), rest_wav * 1.18)

    # Selecting another component resets the slider around that component's z.
    plugin.component_selected = 'default'
    assert plugin.redshift_slider == 0
    assert plugin.redshift == 0
    plugin.redshift_slider = -0.02
    assert_allclose(plugin.redshift, -0.02)
    assert_allclose(col('default'), rest_wav * 0.98)
    plugin.vue_slider_reset()
    plugin.redshift = -0.04
    assert_allclose(col('default'), rest_wav * 0.96)
    plugin.redshift = 0
    plugin.redshift_slider = 0.03
    assert_allclose(plugin.redshift, 0.03)
    assert_allclose(col('default'), rest_wav * 1.03)
    plugin.component_selected = 'second'
    assert plugin.redshift_slider == 0
    assert_allclose(plugin.redshift, 0.18)
    plugin.component_selected = 'default'
    plugin.redshift = 0
    plugin.component_selected = 'second'
    plugin.redshift = 0.1

    # toggling visibility only affects the current component's display state
    plugin.vue_toggle_line_visibility(0)
    assert component_lines_field('show') == [False, True]

    # switching to another component keeps its own (unaffected) visibility...
    plugin.component_selected = 'default'
    assert component_lines_field('show') == [True, True]
    assert_allclose(component_lines_field('obs'), rest_wav)

    # ...and switching back restores the toggled state and redshifted values
    plugin.component_selected = 'second'
    assert component_lines_field('show') == [False, True]
    assert_allclose(component_lines_field('obs'), rest_wav * 1.1)

    # renaming moves the shifted column to the new name and keeps the redshift
    plugin.component.rename_choice('second', 'renamed')
    assert plugin._get_data_component_id(line_data, 'observed wavelength:second') is None
    assert_allclose(col('renamed'), rest_wav * 1.1)
    assert plugin.component_selected == 'renamed'
    assert plugin.redshift == 0.1

    # the plugin-managed component column should also reflect the rename
    assert 'observed wavelength:renamed' in line_data.meta['_jdaviz_plugin_component_column']
    assert 'observed wavelength:second' not in line_data.meta['_jdaviz_plugin_component_column']

    # component_lines follows the rename, keeping the shifted values and
    # per-line visibility state
    assert component_lines_field('linename') == ['Ha', 'line2']
    assert_allclose(component_lines_field('obs'), rest_wav * 1.1)
    assert component_lines_field('show') == [False, True]

    # removing a component removes its column, leaving others untouched
    plugin.component.remove_choice('renamed')
    assert plugin._get_data_component_id(line_data, 'observed wavelength:renamed') is None
    assert plugin.component_selected == 'default'
    assert plugin.redshift == 0
    assert_allclose(col('default'), rest_wav)

    # the plugin-managed component column should no longer include the removed component
    assert 'observed wavelength:renamed' not in line_data.meta['_jdaviz_plugin_component_column']

    # component_lines reflects the fallback to 'default', unshifted and visible
    assert_allclose(component_lines_field('obs'), rest_wav)
    assert component_lines_field('show') == [True, True]


def test_spectral_lines_slider_range_uses_widest_visible_viewer(deconfigged_helper, spectrum1d):
    deconfigged_helper._app.state.dev_spectral_lines = True
    deconfigged_helper.load(spectrum1d, format='1D Spectrum', data_label='my_spec')
    app = deconfigged_helper._app
    plugin = app.get_tray_item_from_name('g-spectral-lines')

    loader = deconfigged_helper.loaders['object']
    loader.object = QTable({'wavelength': [6562.8, 7000] * u.AA})
    loader.format = 'Spectral Lines'
    importer = loader.importer
    importer.data_label = 'lines'
    importer.viewer.create_new = ''
    importer()

    source = app.data_collection['lines']
    component_data = next(iter(source._spectral_line_component_data.values()))
    first_viewer = app.get_viewer('1D Spectrum')
    second_viewer = app._on_new_viewer(
        NewViewerMessage(Spectrum1DViewer, None, sender=app), name='second spectrum')
    first_viewer.data_menu.add_data(component_data.label)
    second_viewer.data_menu.add_data(component_data.label)

    first_viewer.state.x_min, first_viewer.state.x_max = 6600, 6700
    second_viewer.state.x_min, second_viewer.state.x_max = 6500, 6800
    first_half_range = abs(6700 - 6600) / abs((6700 + 6600) / 2)
    second_half_range = abs(6800 - 6500) / abs((6800 + 6500) / 2)
    assert_allclose(plugin.redshift_slider_half_range, round(second_half_range, 2))

    second_viewer.data_menu.set_layer_visibility(component_data.label, False)
    assert_allclose(plugin.redshift_slider_half_range, round(first_half_range, 2))

    first_viewer.data_menu.set_layer_visibility(component_data.label, False)
    assert plugin.redshift_slider_half_range == 0.1


def test_spectral_lines_workflow(deconfigged_helper, spectrum1d):
    deconfigged_helper._app.state.dev_spectral_lines = True
    deconfigged_helper.load(spectrum1d, format='1D Spectrum', data_label='my_spec')
    viewer = deconfigged_helper._app.get_viewer('1D Spectrum')
    original_marks = list(viewer.figure.marks)

    rest_wav = np.array([6500., 7000., 7500.])
    ldr = deconfigged_helper.loaders['object']
    ldr.object = QTable({'wavelength': rest_wav * u.AA})
    ldr.format = 'Spectral Lines'
    importer = ldr.importer
    importer.data_label = 'lines'
    importer.viewer.create_new = 'Spectral Line Table'
    importer()

    table_menu = deconfigged_helper.viewers['Spectral Line Table'].data_menu
    assert table_menu.data_labels_loaded == ['lines']
    assert not any(isinstance(layer, BqplotVerticalLineLayerArtist) for layer in viewer.layers)
    assert list(viewer.figure.marks) == original_marks

    menu = deconfigged_helper.viewers['1D Spectrum'].data_menu
    plugin = deconfigged_helper._app.get_tray_item_from_name('g-spectral-lines')
    plugin.component.add_choice('second')
    plugin.component_selected = 'default'
    assert {'lines [default]', 'lines [second]'} <= set(menu.data_labels_unloaded)
    assert 'lines' not in menu.data_labels_unloaded
    menu.add_data('lines [default]')
    menu.add_data('lines [second]')
    artists = {layer.layer.label: layer for layer in viewer.layers
               if isinstance(layer, BqplotVerticalLineLayerArtist)}
    assert set(artists) == {'lines [default]', 'lines [second]'}
    artist = artists['lines [default]']
    mark = artist.line_mark
    assert mark in viewer.figure.marks
    assert mark.visible
    x = np.asarray(mark.x)
    assert_allclose(x[np.isfinite(x)], np.repeat(rest_wav, 2))
    default_layer_item = next(item for item in menu._obj.layer_items
                              if item['label'] == 'lines [default]')
    assert default_layer_item['renameable'] is False

    menu.set_layer_visibility('lines [default]', False)
    assert not mark.visible
    menu.set_layer_visibility('lines [default]', True)
    assert mark.visible

    assert table_menu.data_labels_loaded == ['lines']
    assert {'lines [default]', 'lines [second]'} <= set(menu.data_labels_loaded)
    assert 'lines' not in menu.data_labels_loaded
    assert 'lines' not in menu.data_labels_unloaded
    with np.testing.assert_raises(ValueError):
        menu.add_data('lines')
    assert len([layer for layer in viewer.layers
                if isinstance(layer, BqplotVerticalLineLayerArtist)]) == 2

    menu.layer.selected = ['lines [default]']
    assert menu._obj.delete_enabled
    assert menu._obj.delete_app_enabled
    with np.testing.assert_raises_regex(ValueError, 'cannot be renamed'):
        menu.rename('lines [default]', 'renamed default')

    plugin.redshift = 0.05
    assert mark in viewer.figure.marks
    assert mark.visible
    x = np.asarray(mark.x)
    assert_allclose(x[np.isfinite(x)], np.repeat(rest_wav * 1.05, 2))
    assert_allclose(artists['lines [second]'].line_mark.x[
        np.isfinite(artists['lines [second]'].line_mark.x)], np.repeat(rest_wav, 2))

    default_data = artists['lines [default]'].layer
    second_data = artists['lines [second]'].layer
    line_table_data = deconfigged_helper._app.data_collection['lines']
    menu.remove_from_app()
    assert line_table_data in deconfigged_helper._app.data_collection
    assert ('observed wavelength:default' not in
            line_table_data.meta['_jdaviz_plugin_component_column'])
    assert default_data not in deconfigged_helper._app.data_collection
    assert second_data in deconfigged_helper._app.data_collection
    assert not any(layer.layer is default_data for layer in viewer.layers)
    assert any(layer.layer is second_data for layer in viewer.layers)
    assert table_menu.data_labels_loaded == ['lines']

    menu.layer.selected = ['lines [second]']
    menu.remove_from_viewer()
    assert second_data in deconfigged_helper._app.data_collection
    assert not any(layer.layer is second_data for layer in viewer.layers)
    plugin.remove_component('second')
    assert second_data not in deconfigged_helper._app.data_collection
    assert 'observed wavelength:second' not in line_table_data.meta[
        '_jdaviz_plugin_component_column']
