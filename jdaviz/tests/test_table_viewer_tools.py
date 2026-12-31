"""
Tests for table viewer tools: TableHighlightSelected, TableZoomToSelected, TableSubset.
"""

import numpy as np
import pytest

from astropy import units as u
from astropy.coordinates import SkyCoord
from astropy.nddata import NDData
from astropy.table import QTable, Table
from glue.core.roi import CircularROI
from glue.core.subset import ElementSubsetState, RangeSubsetState, RoiSubsetState

from jdaviz.core.marks import PluginScatter, TableSelectionMark
from jdaviz.core.events import SnackbarMessage


class TestTableViewerTools:
    """Test table viewer tools (highlight, zoom, subset)."""

    @pytest.fixture(autouse=True)
    def setup_method(self, deconfigged_helper, image_2d_wcs, sky_coord_only_source_catalog):
        """Set up deconfigged app with image and catalog data using existing fixtures."""
        deconfigged_helper._app.state.dev_mos_loader = True
        # Create image using the fixture WCS
        arr = np.arange(10000).reshape((100, 100))
        ndd = NDData(arr, wcs=image_2d_wcs)
        deconfigged_helper.load(ndd, data_label='test_image')

        # Use the existing catalog fixture - load into a Table viewer
        self.catalog = sky_coord_only_source_catalog
        ldr = deconfigged_helper.loaders['object']
        ldr.object = self.catalog
        ldr.format = 'Source Catalog'
        ldr.importer.viewer.create_new = 'Source Catalog Table'
        ldr.load()

        self._app = deconfigged_helper
        self.wcs = image_2d_wcs

        # Get the image viewer
        image_viewers = list(deconfigged_helper._app.get_viewers_of_cls('ImvizImageView'))
        assert len(image_viewers) == 1
        self.viewer = image_viewers[0]

        # Set viewer shape for zoom testing
        self.viewer.shape = (400, 400)
        self.viewer.state._set_axes_aspect_ratio(1)

        # Get the table viewer
        self.table_viewer_user_api = deconfigged_helper.viewers['Source Catalog Table']
        self.table_viewer = self.table_viewer_user_api._obj.glue_viewer

    @pytest.mark.parametrize('composite', [False, True])
    @pytest.mark.parametrize('subset_type', ['spectral', 'spatial'])
    @pytest.mark.parametrize(
        ('viewer_name', 'excluded_types'),
        [('Source Catalog Table', ('spectral',)),
         ('Spectral Line Table', ('spatial',)),
         ('Table', ('spatial', 'spectral'))])
    def test_image_and_spectral_subsets_excluded(self, spectrum1d, composite, subset_type,
                                                 viewer_name, excluded_types):
        # Only subset types meaningful for a table viewer's catalog kind are
        # added as layers: spatial subsets in source catalog viewers, spectral
        # subsets in spectral line viewers, and neither in generic table viewers.
        app = self._app._app
        app.state.dev_spectral_lines = True

        if viewer_name == 'Spectral Line Table':
            ldr = self._app.loaders['object']
            ldr.object = QTable({'wavelength': [6562.8, 7000.0] * u.AA,
                                 'name': ['Ha', 'line2']})
            ldr.format = 'Spectral Lines'
            ldr.importer.viewer.create_new = viewer_name
            ldr.load()
        elif viewer_name == 'Table':
            ldr = self._app.loaders['object']
            ldr.object = Table({'col1': [1, 2, 3], 'col2': [4, 5, 6]})
            ldr.format = 'Generic Catalog'
            ldr.importer.col_other = ['col1', 'col2']
            ldr.importer.viewer.create_new = viewer_name
            ldr.load()
        table_viewer = self._app.viewers[viewer_name]._obj.glue_viewer
        assert table_viewer._excluded_subset_types == excluded_types

        if subset_type == 'spectral':
            self._app.load(spectrum1d, format='1D Spectrum', data_label='spectrum')
            spectrum = app.data_collection['spectrum']
            att = spectrum.world_component_ids[0]
            state = RangeSubsetState(6200, 6800, att=att)
            other_state = RangeSubsetState(7000, 7400, att=att)
        else:
            image = app.data_collection['test_image[DATA]']
            yatt, xatt = image.pixel_component_ids
            state = RoiSubsetState(xatt=xatt, yatt=yatt, roi=CircularROI(25, 25, 5))
            other_state = RoiSubsetState(xatt=xatt, yatt=yatt, roi=CircularROI(50, 50, 5))
        if composite:
            state = state | other_state
        group = app.data_collection.new_subset_group(
            label=f'{subset_type} subset', subset_state=state)

        expect_included = subset_type not in excluded_types

        def check():
            in_layers = any(layer.layer.label == group.label
                            for layer in table_viewer.state.layers)
            in_choices = group.label in table_viewer.data_menu.layer.choices
            assert in_layers is expect_included
            assert in_choices is expect_included

        check()

        # Behavior must be the same when table data is added again.
        catalog = table_viewer.widget_table.data
        table_viewer.remove_data(catalog)
        table_viewer.add_data(catalog)
        check()

    def test_focus_mode_tool_visibility(self):
        toolbar = self.table_viewer.toolbar
        self._app._app.state.focus_viewer = self.table_viewer.reference

        visible = {
            tool_id for tool_id in toolbar.tools
            if toolbar._is_visible(tool_id)
        }
        assert visible == {
            'jdaviz:table_add_column',
            'jdaviz:table_columns_visible',
            'jdaviz:viewer_focus_toggle',
            'jdaviz:viewer_popout',
        }

        toolbar.tools['jdaviz:table_add_column'].activate()
        assert toolbar._is_visible('jdaviz:table_apply_add_column')

    def test_data_association_column_sync_state(self):
        column_name = next(
            header['value'] for header in self.table_viewer.widget_table._get_headers()
            if header['value'].startswith('Data: ')
        )
        assert self.table_viewer.state.is_synced(column_name)

        self.table_viewer.state.column_sync_state = {column_name: False}

        headers = {
            header['value']: header
            for header in self.table_viewer.widget_table._get_headers()
        }
        assert not headers[column_name]['synced']

    def test_table_highlight_tool_activates(self):
        """Test that TableHighlightSelected tool activates properly."""
        toolbar = self.table_viewer.toolbar

        # Activate the highlight tool
        assert 'jdaviz:table_highlight_selected' in toolbar.tools
        tool = toolbar.tools['jdaviz:table_highlight_selected']

        # Check that selection is enabled initially (TableRowSelect is the default
        # tool when row-link columns exist)
        assert self.table_viewer.widget_table.selection_enabled

        # Activate the tool
        tool.activate()

        # Check that selection checkboxes are now enabled
        assert self.table_viewer.widget_table.selection_enabled

        # Check that toolbar is in override mode
        assert toolbar.tool_override_mode == 'Table Highlight Selection'

        # Check that image viewer toolbar is also overridden
        image_toolbar = self.viewer.toolbar
        assert image_toolbar.tool_override_mode == 'Table Highlight Selection'

        # Restore toolbar
        toolbar.restore_tools()

        # After restore, TableRowSelect re-activates (selection still enabled)
        assert self.table_viewer.widget_table.selection_enabled
        assert toolbar.tool_override_mode == ''

    def test_table_highlight_marks_appear(self):
        """Test that highlight marks appear in image viewer when rows are checked."""
        toolbar = self.table_viewer.toolbar
        tool = toolbar.tools['jdaviz:table_highlight_selected']
        tool.activate()

        # Check some rows
        self.table_viewer.widget_table.checked = [0, 2]

        # Check that marks are visible in the image viewer
        marks = [m for m in self.viewer.figure.marks if isinstance(m, PluginScatter)]

        # There should be at least one PluginScatter mark for selection
        assert len(marks) > 0

        # Restore and check marks are cleared
        toolbar.restore_tools()

    def test_table_zoom_tool_activates(self):
        """Test that TableZoomToSelected tool activates properly."""
        toolbar = self.table_viewer.toolbar

        assert 'jdaviz:table_zoom_to_selected' in toolbar.tools
        tool = toolbar.tools['jdaviz:table_zoom_to_selected']

        # Activate the tool
        tool.activate()

        # Check that selection checkboxes are enabled
        assert self.table_viewer.widget_table.selection_enabled

        # Check that toolbar is in override mode with correct title
        assert toolbar.tool_override_mode == 'Table Zoom Selection'

        # Check that custom widgets are present (viewer dropdown)
        assert len(toolbar.custom_widget_items) > 0

        # Check that image viewer toolbar is also overridden
        image_toolbar = self.viewer.toolbar
        assert image_toolbar.tool_override_mode == 'Table Zoom Selection'

        toolbar.restore_tools()

    def test_table_zoom_applies_correct_limits(self):
        """Test that zoom-to-selected sets correct viewer limits."""
        toolbar = self.table_viewer.toolbar
        tool = toolbar.tools['jdaviz:table_zoom_to_selected']
        tool.activate()

        # Get initial viewer limits
        initial_limits = (
            self.viewer.state.x_min, self.viewer.state.x_max,
            self.viewer.state.y_min, self.viewer.state.y_max
        )

        # Check some rows (use first 3 catalog sources)
        self.table_viewer.widget_table.checked = [0, 1, 2]

        # Get the apply tool and activate it
        apply_tool = toolbar.tools['jdaviz:table_apply_zoom']
        apply_tool.activate()

        # The viewer limits should have changed
        new_limits = (
            self.viewer.state.x_min, self.viewer.state.x_max,
            self.viewer.state.y_min, self.viewer.state.y_max
        )
        new_x_min, new_x_max, new_y_min, new_y_max = new_limits

        # Check that limits changed (zoomed in to the selected points)
        assert new_limits != initial_limits

        # Convert the catalog coordinates to pixels and verify they're within bounds
        selected_rows = [0, 1, 2]
        ras = self.catalog['ra'][selected_rows]
        decs = self.catalog['dec'][selected_rows]
        skycoords = SkyCoord(ra=ras, dec=decs)

        # Get pixel coordinates in reference data frame
        pixel_coords = self.viewer.state.reference_data.coords.world_to_pixel(skycoords)
        xs, ys = pixel_coords[0], pixel_coords[1]

        # All selected points should be within the new view bounds
        for x, y in zip(xs, ys):
            assert new_x_min <= x <= new_x_max, \
                f"Point x={x} outside view bounds [{new_x_min}, {new_x_max}]"
            assert new_y_min <= y <= new_y_max, \
                f"Point y={y} outside view bounds [{new_y_min}, {new_y_max}]"

    def test_table_zoom_single_point(self):
        """Test that zoom-to-selected works for a single point."""
        toolbar = self.table_viewer.toolbar
        tool = toolbar.tools['jdaviz:table_zoom_to_selected']
        tool.activate()

        # Check only one row
        self.table_viewer.widget_table.checked = [0]

        # Get the apply tool and activate it
        apply_tool = toolbar.tools['jdaviz:table_apply_zoom']
        apply_tool.activate()

        # Get the new limits
        new_x_min = self.viewer.state.x_min
        new_x_max = self.viewer.state.x_max
        new_y_min = self.viewer.state.y_min
        new_y_max = self.viewer.state.y_max

        # The view should be zoomed to a small area around the single point
        x_range = new_x_max - new_x_min
        y_range = new_y_max - new_y_min

        # Single point should still have some reasonable zoom range
        assert x_range > 0
        assert y_range > 0

        # The point should be within bounds
        ra = self.catalog['ra'][0]
        dec = self.catalog['dec'][0]
        skycoord = SkyCoord(ra=ra * u.deg, dec=dec * u.deg)

        pixel_coords = self.viewer.state.reference_data.coords.world_to_pixel(skycoord)
        px, py = float(pixel_coords[0]), float(pixel_coords[1])

        assert new_x_min <= px <= new_x_max
        assert new_y_min <= py <= new_y_max

    def test_table_subset_tool_activates(self):
        """Test that TableSubset tool activates properly."""
        toolbar = self.table_viewer.toolbar

        assert 'jdaviz:table_subset' in toolbar.tools
        tool = toolbar.tools['jdaviz:table_subset']

        # Activate the tool
        tool.activate()

        # Check that selection checkboxes are enabled
        assert self.table_viewer.widget_table.selection_enabled

        # Check that toolbar is in override mode with correct title
        assert toolbar.tool_override_mode == 'Table Subset Selection'

        # Check that image viewer toolbar is also overridden
        image_toolbar = self.viewer.toolbar
        assert image_toolbar.tool_override_mode == 'Table Subset Selection'

        toolbar.restore_tools()

    @pytest.mark.parametrize('accept', [False, True])
    @pytest.mark.parametrize('editing', [False, True])
    def test_table_subset_close_hides_checkboxes(self, accept, editing):
        table = self.table_viewer
        dc = table.session.data_collection
        target = None
        if editing:
            target = dc.new_subset_group(subset_state=ElementSubsetState(
                indices=[0, 1], data=table.widget_table.data))
            table.session.edit_subset_mode.edit_subset = [target]
        else:
            table.session.edit_subset_mode.edit_subset = []
        count = len(dc.subset_groups)
        table.toolbar.tools['jdaviz:table_subset'].activate()
        table.widget_table.checked = [2]
        assert table.widget_table.selection_enabled

        if accept:
            table.toolbar.tools['jdaviz:table_apply_subset'].activate()
        else:
            table.toolbar.vue_restore_tools()

        assert not table.widget_table.selection_enabled
        assert table.toolbar.tool_override_mode == ''
        assert table._table_subset_draft is None
        assert len(dc.subset_groups) == count + int(accept and not editing)
        if editing:
            assert list(target.subset_state.indices) == ([2] if accept else [0, 1])

    def test_table_subset_warns_without_table(self):
        table = self.table_viewer
        tool = table.toolbar.tools['jdaviz:table_subset']
        table.widget_table.data = None

        tool.activate()

        assert self._app.plugins['Logger'].history[-1]['text'] == (
            'Load a table before creating a table subset.')
        assert self._app.plugins['Logger'].history[-1]['color'] == 'warning'
        assert table._table_subset_draft is None
        assert table.toolbar.tool_override_mode == ''

    def test_table_subset_warns_for_non_table_subset(self):
        table = self.table_viewer
        data = table.widget_table.data
        dc = table.session.data_collection
        target = dc.new_subset_group(
            subset_state=RangeSubsetState(0, 1, att=data.main_components[0]))
        self._app.plugins['Subset Tools'].subset.selected = target.label

        table.toolbar.tools['jdaviz:table_subset'].activate()

        warning = self._app.plugins['Logger'].history[-1]
        assert warning['text'] == (
            'Only an explicit row subset created on this table can be edited here. '
            'Select a table subset or Create New in Subset Tools.')
        assert warning['color'] == 'warning'
        assert table.toolbar.tool_override_mode == ''

    def test_table_subset_warns_when_target_changes(self):
        table = self.table_viewer
        dc = table.session.data_collection
        toolbar = table.toolbar
        toolbar.tools['jdaviz:table_subset'].activate()
        table.widget_table.checked = [0]
        toolbar.tools['jdaviz:table_apply_subset'].activate()
        target = dc.subset_groups[-1]

        table.toolbar.tools['jdaviz:table_subset'].activate()
        table.widget_table.checked = [1]
        self._app.plugins['Subset Tools'].subset.selected = target.label
        warning = self._app.plugins['Logger'].history[-1]
        assert warning['text'] == (
            'This table tool is still creating a new subset. The selection change was ignored '
            'by this tool. Close and reopen it to edit the newly selected subset.')
        assert warning['color'] == 'warning'
        toolbar.tools['jdaviz:table_apply_subset'].activate()
        assert list(dc.subset_groups[-1].subset_state.indices) == [1]
        assert list(target.subset_state.indices) == [0]

    def test_table_subset_warns_when_table_changes(self):
        table = self.table_viewer
        dc = table.session.data_collection
        table.toolbar.tools['jdaviz:table_subset'].activate()
        table.widget_table.checked = [1]
        count = len(dc.subset_groups)

        table.remove_data(table.widget_table.data)

        warning = self._app.plugins['Logger'].history[-1]
        assert warning['text'] == (
            'The table changed; pending subset edits were discarded. '
            'Close and reopen the table subset tool to continue.')
        assert warning['color'] == 'warning'
        assert table._table_subset_draft is None
        assert table.toolbar.tool_override_mode == ''
        assert len(dc.subset_groups) == count

    def test_table_subset_warns_when_subset_changes(self):
        table = self.table_viewer
        dc = table.session.data_collection
        data = table.widget_table.data
        toolbar = table.toolbar
        toolbar.tools['jdaviz:table_subset'].activate()
        table.widget_table.checked = [0]
        toolbar.tools['jdaviz:table_apply_subset'].activate()
        target = dc.subset_groups[-1]
        self._app.plugins['Subset Tools'].subset.selected = target.label
        toolbar.tools['jdaviz:table_subset'].activate()
        table.widget_table.checked = [1]

        target.subset_state = ElementSubsetState(indices=[2], data=data)
        toolbar.tools['jdaviz:table_apply_subset'].activate()

        warning = self._app.plugins['Logger'].history[-1]
        assert warning['text'] == (
            'The subset changed; pending table edits were discarded. '
            'Close and reopen the table subset tool to continue.')
        assert warning['color'] == 'warning'
        assert table.toolbar.tool_override_mode == ''
        assert list(target.subset_state.indices) == [2]

    def test_table_subset_combination_mode_warning(self):
        table = self.table_viewer
        dc = table.session.data_collection
        toolbar = table.toolbar
        toolbar.tools['jdaviz:table_subset'].activate()
        table.widget_table.checked = [0]
        toolbar.tools['jdaviz:table_apply_subset'].activate()
        target = dc.subset_groups[-1]

        subset_tools = self._app.plugins['Subset Tools']
        subset_tools.subset.selected = target.label
        subset_tools.combination_mode.selected = 'and'
        toolbar.tools['jdaviz:table_subset'].activate()
        table.widget_table.checked = [1]
        toolbar.tools['jdaviz:table_apply_subset'].activate()

        warning = self._app.plugins['Logger'].history[-1]
        assert warning['text'] == (
            f'Combination modes do not apply to table subsets. "{target.label}" '
            'was updated to match the checked rows.')
        assert warning['color'] == 'warning'
        assert list(target.subset_state.indices) == [1]

    def test_table_subset_creates_subset(self):
        """Test that applying subset creates a subset in the data collection."""
        toolbar = self.table_viewer.toolbar
        tool = toolbar.tools['jdaviz:table_subset']
        tool.activate()

        # Get initial subset count
        initial_subset_count = len(self._app._app.data_collection.subset_groups)

        # Check some rows
        self.table_viewer.widget_table.checked = [0, 1, 2]

        # Get the apply tool and activate it
        apply_tool = toolbar.tools['jdaviz:table_apply_subset']
        apply_tool.activate()

        # A new subset should have been created
        new_subset_count = len(self._app._app.data_collection.subset_groups)
        assert new_subset_count == initial_subset_count + 1
        group = self._app._app.data_collection.subset_groups[-1]
        assert any(layer.layer.label == group.label for layer in self.table_viewer.state.layers)

    def test_select_table_row_tool_in_image_viewer(self):
        """Test that SelectTableRow tool is available in image viewer when table tool is active."""
        # Activate a table selection tool
        table_toolbar = self.table_viewer.toolbar
        table_toolbar.tools['jdaviz:table_highlight_selected'].activate()

        # Check that image viewer toolbar has the select_table_row tool
        image_toolbar = self.viewer.toolbar
        assert 'jdaviz:select_table_row' in image_toolbar.tools

        # The tool should have the table viewer ID set
        select_tool = image_toolbar.tools['jdaviz:select_table_row']
        assert select_tool._table_viewer_id == self.table_viewer.reference_id

        # The tool should be active (auto-activated when table tool is activated)
        assert image_toolbar.active_tool_id == 'jdaviz:select_table_row'

        table_toolbar.restore_tools()

    def test_toolbar_titles_match(self):
        """Test that table and image viewer toolbar titles match."""
        table_toolbar = self.table_viewer.toolbar
        image_toolbar = self.viewer.toolbar

        # Test each tool
        for tool_id, expected_title in [
            ('jdaviz:table_highlight_selected', 'Table Highlight Selection'),
            ('jdaviz:table_zoom_to_selected', 'Table Zoom Selection'),
            ('jdaviz:table_subset', 'Table Subset Selection'),
        ]:
            table_toolbar.tools[tool_id].activate()

            assert table_toolbar.tool_override_mode == expected_title
            assert image_toolbar.tool_override_mode == expected_title

            table_toolbar.restore_tools()

    def test_checked_rows_persist_after_apply(self):
        """Test that checked rows persist after applying zoom or subset."""
        toolbar = self.table_viewer.toolbar

        # Test with zoom tool
        toolbar.tools['jdaviz:table_zoom_to_selected'].activate()
        self.table_viewer.widget_table.checked = [0, 1, 2]
        assert len(self.table_viewer.widget_table.checked) == 3

        toolbar.tools['jdaviz:table_apply_zoom'].activate()

        # Checked rows should persist (not cleared)
        assert len(self.table_viewer.widget_table.checked) == 3

    def test_is_enabled_returns_correct_state(self):
        """Test that apply tools are disabled when no rows are checked."""
        toolbar = self.table_viewer.toolbar

        # Activate zoom tool
        toolbar.tools['jdaviz:table_zoom_to_selected'].activate()

        apply_tool = toolbar.tools['jdaviz:table_apply_zoom']

        # Should be disabled with no rows checked (non-empty disabled_msg)
        msg = apply_tool.disabled_msg()
        assert msg != ''
        assert 'Select rows' in msg

        # Check some rows
        self.table_viewer.widget_table.checked = [0, 1]

        # Should now be enabled (empty disabled_msg)
        msg = apply_tool.disabled_msg()
        assert msg == ''

        toolbar.restore_tools()

    def test_add_column(self):
        """
        Test that add_column adds a new column to the table, and that the
        expected errors are raised when trying to do this incorrectly.
        """
        tv = self.table_viewer

        # add a new column with valid data
        new_data = ['a', 'b', 'c', 'd', 'e']
        tv.add_column('new_col', new_data)

        # make sure the column was added to the table in the viewer
        assert 'new_col' in [c.label for c in tv.widget_table.data.components]
        assert np.all(tv.widget_table.data.get_component('new_col').data == new_data)

        # try to add a column with a name that already exists, should raise ValueError
        m = "Column 'ra' already exists in the table. Use update_column to update it instead."
        with pytest.raises(ValueError, match=m):
            tv.add_column('ra', new_data)

        # try to add a column with data of incorrect length, should raise ValueError
        m = "Length of new column data does not match number of rows in the table."
        with pytest.raises(ValueError, match=m):
            tv.add_column('new_col_invalid', ['a', 'b'])

        # try to add a column with non-string that can't be converted to a string
        # should raise ValueError
        class BadString:
            def __str__(self):
                return 42

        with pytest.raises(ValueError, match='Column name must be convertible to a string.'):
            tv.add_column(BadString(), new_data)

        # but a non-string that CAN be converted to a string should work (e.g. an int)
        tv.add_column(123, new_data)
        assert '123' in [c.label for c in tv.widget_table.data.components]

        # adding a column with data=None should create a column of all None values
        # (this logic was retained from how MosViz handled this)
        tv.add_column('none_col', None)
        assert 'none_col' in [c.label for c in tv.widget_table.data.components]
        assert np.all(tv.widget_table.data.get_component('none_col').data == [None])

        # ensure that user-defined columns are editable by default
        editable = [x.label for x in list(tv.state.editable_components)]
        assert 'new_col' in editable
        assert '123' in editable
        assert 'none_col' in editable

    def test_add_column_toolbar_types_and_edits(self, monkeypatch):
        tv = self.table_viewer
        toolbar = tv.toolbar
        messages = []
        broadcast = tv.session.hub.broadcast

        def capture(message):
            if isinstance(message, SnackbarMessage):
                messages.append(message)
            broadcast(message)

        monkeypatch.setattr(tv.session.hub, 'broadcast', capture)

        def add(name, dtype, fill):
            toolbar.tools['jdaviz:table_add_column'].activate()
            toolbar.custom_widget_selected = [name, dtype, fill]
            toolbar.tools['jdaviz:table_apply_add_column'].activate()

        toolbar.tools['jdaviz:table_add_column'].activate()
        assert [widget['type'] for widget in toolbar.custom_widget_items] == [
            'text', 'select', 'text']
        assert toolbar.custom_widget_selected == ['', 'float', '']
        toolbar.restore_tools()

        add('empty_float', 'float', '')
        assert np.isnan(tv.widget_table.data['empty_float']).all()
        add('filled_float', 'float', '1.5')
        assert np.all(tv.widget_table.data['filled_float'] == 1.5)
        add('empty_string', 'string', '')
        add('numeric_string', 'string', '123')
        assert tv.widget_table.data.get_component('empty_string').data.dtype == np.dtype('U32')
        assert np.all(tv.widget_table.data['empty_string'] == '')
        assert np.all(tv.widget_table.data['numeric_string'] == '123')

        table = tv.widget_table
        table.vue_cell_edited({'row': 0, 'column': 'numeric_string', 'value': 'hello'})
        assert table.data['numeric_string'][0] == 'hello'
        table.vue_cell_edited({'row': 0, 'column': 'empty_string', 'value': 'a' * 32})
        assert table.data['empty_string'][0] == 'a' * 32
        assert not messages
        table.vue_cell_edited({'row': 0, 'column': 'empty_string', 'value': 'b' * 33})
        assert table.data['empty_string'][0] == 'b' * 32
        assert 'truncated to 32 characters' in messages[-1].text
        assert messages[-1].color == 'warning'

        add('too_long', 'string', 'c' * 33)
        assert np.all(table.data['too_long'] == 'c' * 32)
        assert 'truncated to 32 characters' in messages[-1].text
        assert messages[-1].color == 'warning'
        assert toolbar.tool_override_mode != 'Add Column'
        n_messages = len(messages)
        add('max_length', 'string', 'c' * 32)
        assert table.data['max_length'][0] == 'c' * 32
        assert len(messages) == n_messages

        add('invalid_float', 'float', 'hello')
        assert 'invalid_float' not in [str(c) for c in table.data.main_components]
        assert 'valid float' in messages[-1].text
        assert toolbar.tool_override_mode == 'Add Column'
        toolbar.restore_tools()

        add('empty_float', 'float', '1')
        assert 'already exists' in messages[-1].text
        assert toolbar.tool_override_mode == 'Add Column'
        toolbar.restore_tools()

    def test_numeric_cell_edit_type_errors(self, monkeypatch):
        tv = self.table_viewer
        tv.add_column('float_col', [1.5] * 5)
        tv.add_column('int_col', [1] * 5)
        table = tv.widget_table
        messages = []
        broadcast = tv.session.hub.broadcast

        def capture(message):
            if isinstance(message, SnackbarMessage):
                messages.append(message)
            broadcast(message)

        monkeypatch.setattr(tv.session.hub, 'broadcast', capture)

        for column, value, expected_type in [('float_col', 'hello', 'float'),
                                             ('int_col', '1.5', 'integer')]:
            original = table.data[column][0]
            table.vue_cell_edited({'row': 0, 'column': column, 'value': value})
            assert table.data[column][0] == original
            assert column in messages[-1].text
            assert expected_type in messages[-1].text
            assert messages[-1].color == 'error'

        n_messages = len(messages)
        table.vue_cell_edited({'row': 0, 'column': 'float_col', 'value': '2.5'})
        table.vue_cell_edited({'row': 0, 'column': 'int_col', 'value': '2'})
        assert table.data['float_col'][0] == 2.5
        assert table.data['int_col'][0] == 2
        assert len(messages) == n_messages

        table.data.get_component('int_col').units = 'm'
        table.state.column_display_units = {'int_col': 'cm'}
        table.vue_cell_edited({'row': 0, 'column': 'int_col', 'value': '360.0'})
        assert table.data['int_col'][0] == 4
        assert len(messages) == n_messages
        table.vue_cell_edited({'row': 0, 'column': 'int_col', 'value': 'invalid'})
        assert table.data['int_col'][0] == 4
        assert 'int_col' in messages[-1].text
        assert messages[-1].color == 'error'

    def test_update_column(self):
        """
        Test that update_column updates an existing column in the table, and that the
        expected errors are raised when trying to do this incorrectly.
        """
        tv = self.table_viewer

        # update an existing column with valid data
        new_ra_data = [10, 20, 30, 40, 50]
        tv.update_column('ra', new_ra_data)

        # make sure the column was updated in the table in the viewer
        assert np.all(tv.widget_table.data.get_component('ra').data == new_ra_data)

        # try to update a column that doesn't exist, should raise ValueError
        m = "Column 'nonexistent_col' does not exist in the table. Use add_column to add it first."
        with pytest.raises(ValueError, match=m):
            tv.update_column('nonexistent_col', new_ra_data)

        # try to update a column with data of incorrect length, should raise ValueError
        m = "Length of new column data does not match number of rows in the table."
        with pytest.raises(ValueError, match=m):
            tv.update_column('ra', [10, 20])

    def test_rename_column(self):
        """Test that rename_column renames a column and raises errors appropriately."""
        tv = self.table_viewer_user_api
        tv_obj = self.table_viewer

        # add a custom column so we have something user-defined to rename
        tv.add_column('custom_col', [1, 2, 3, 4, 5])
        assert 'custom_col' in [c.label for c in tv_obj.widget_table.data.components]

        # rename it
        tv.rename_column('custom_col', 'renamed_col')
        assert 'renamed_col' in [c.label for c in tv_obj.widget_table.data.components]
        assert 'custom_col' not in [c.label for c in tv_obj.widget_table.data.components]

        # renaming a column that does not exist raises ValueError
        with pytest.raises(ValueError, match="Column 'nonexistent' not found in the table."):
            tv.rename_column('nonexistent', 'anything')

        # new_name must be a non-empty string
        with pytest.raises(ValueError, match="new_name must be a non-empty string."):
            tv.rename_column('renamed_col', '   ')

    def test_remove_column(self):
        """Test that remove_column removes custom columns and protects role columns."""
        tv = self.table_viewer_user_api
        tv_obj = self.table_viewer

        # add a custom column then remove it
        tv.add_column('to_remove', [10, 20, 30, 40, 50])
        assert 'to_remove' in [c.label for c in tv_obj.widget_table.data.components]

        tv.remove_column('to_remove')
        assert 'to_remove' not in [c.label for c in tv_obj.widget_table.data.components]

        # removing a column that does not exist raises ValueError
        with pytest.raises(ValueError, match="Column 'to_remove' not found in the table."):
            tv.remove_column('to_remove')

        # removing a protected role column (ra/dec set by the catalog loader) raises ValueError
        with pytest.raises(ValueError, match="protected column"):
            tv.remove_column('ra')
        with pytest.raises(ValueError, match="protected column"):
            tv.remove_column('dec')

    def test_add_rename_remove_roundtrip(self):
        """End-to-end: add a custom column, rename it, then remove it via the public API."""
        tv = self.table_viewer_user_api
        tv_obj = self.table_viewer

        tv.add_column('my_col', [0.1, 0.2, 0.3, 0.4, 0.5])
        assert 'my_col' in [c.label for c in tv_obj.widget_table.data.components]

        tv.rename_column('my_col', 'my_col_renamed')
        assert 'my_col_renamed' in [c.label for c in tv_obj.widget_table.data.components]
        assert 'my_col' not in [c.label for c in tv_obj.widget_table.data.components]

        tv.remove_column('my_col_renamed')
        assert 'my_col_renamed' not in [c.label for c in tv_obj.widget_table.data.components]


class TestTableViewerToolsMultipleViewers:
    """Test table viewer tools with multiple image viewers."""

    @pytest.fixture(autouse=True)
    def setup_method(self, deconfigged_helper, image_2d_wcs, sky_coord_only_source_catalog):
        """Set up deconfigged app with image, catalog, and multiple viewers."""
        # Create and load image
        arr = np.arange(10000).reshape((100, 100))
        ndd = NDData(arr, wcs=image_2d_wcs)
        deconfigged_helper.load(ndd, data_label='test_image')

        # Load catalog into a Source Catalog Table viewer
        self.catalog = sky_coord_only_source_catalog
        ldr = deconfigged_helper.loaders['object']
        ldr.object = self.catalog
        ldr.format = 'Source Catalog'
        ldr.importer.viewer.create_new = 'Source Catalog Table'
        ldr.load()

        self.app = deconfigged_helper

        # Create a second image viewer using new_viewers
        vc = deconfigged_helper.new_viewers['Image']
        vc.dataset = 'test_image[DATA]'
        vc.viewer_label = 'Image (2)'
        vc()

        # Get viewers
        image_viewers = list(deconfigged_helper._app.get_viewers_of_cls('ImvizImageView'))
        self.viewer1 = image_viewers[0]
        self.viewer2 = image_viewers[1] if len(image_viewers) > 1 else image_viewers[0]

        # Set viewer shapes
        for v in [self.viewer1, self.viewer2]:
            v.shape = (400, 400)
            v.state._set_axes_aspect_ratio(1)

        # Get table viewer
        self.table_viewer = deconfigged_helper.viewers['Source Catalog Table']._obj.glue_viewer

    def test_zoom_applies_to_all_viewers_by_default(self):
        """Test that zoom applies to all viewers when no specific viewer is selected."""
        toolbar = self.table_viewer.toolbar
        tool = toolbar.tools['jdaviz:table_zoom_to_selected']
        tool.activate()

        # Check some rows
        self.table_viewer.widget_table.checked = [0, 1, 2]

        # Store initial limits for viewer 1
        v1_initial_limits = (
            self.viewer1.state.x_min, self.viewer1.state.x_max,
            self.viewer1.state.y_min, self.viewer1.state.y_max
        )

        # Apply zoom
        toolbar.tools['jdaviz:table_apply_zoom'].activate()

        # Viewer 1 should have been zoomed
        v1_new_limits = (
            self.viewer1.state.x_min, self.viewer1.state.x_max,
            self.viewer1.state.y_min, self.viewer1.state.y_max
        )

        assert v1_new_limits != v1_initial_limits

    def test_all_image_viewers_get_override_toolbar(self):
        """Test that all image viewers get override toolbar when table tool is activated."""
        toolbar = self.table_viewer.toolbar
        toolbar.tools['jdaviz:table_highlight_selected'].activate()

        # Both image viewer toolbars should be in override mode
        assert self.viewer1.toolbar.tool_override_mode == 'Table Highlight Selection'
        assert self.viewer2.toolbar.tool_override_mode == 'Table Highlight Selection'

        toolbar.restore_tools()

        # Both should be restored
        assert self.viewer1.toolbar.tool_override_mode == ''
        assert self.viewer2.toolbar.tool_override_mode == ''


class TestTableViewerToolsWcsLinkedMixedCoords:
    """
    Test table viewer tools with WCS-linked catalogs that have BOTH pixel and sky coordinates.

    This tests the critical case where a catalog has xcentroid/ycentroid pixel coordinates
    from its source image, but is being displayed in a viewer with a DIFFERENT reference
    image. The code must use sky coordinates (RA/Dec) and WCS conversion, NOT the catalog's
    pixel coordinates, to correctly place marks in the viewer.
    """

    @pytest.fixture(autouse=True)
    def setup_method(self, deconfigged_helper, image_2d_wcs, wcs_linked_mixed_coord_catalog):
        """Set up deconfigged app with WCS image and mixed-coordinate catalog."""
        # Create image using the fixture WCS
        arr = np.arange(10000).reshape((100, 100))
        ndd = NDData(arr, wcs=image_2d_wcs)
        deconfigged_helper.load(ndd, data_label='test_image')

        # Load the catalog that has BOTH pixel coords AND sky coords
        # The pixel coords are intentionally wrong for this image's WCS
        self.catalog = wcs_linked_mixed_coord_catalog
        ldr = deconfigged_helper.loaders['object']
        ldr.object = self.catalog
        ldr.format = 'Source Catalog'
        ldr.importer.viewer.create_new = 'Source Catalog Table'
        # Set xcentroid/ycentroid as pixel columns - these are the "wrong" coords
        ldr.importer.col_x.selected = 'xcentroid'
        ldr.importer.col_y.selected = 'ycentroid'
        ldr.load()

        self.app = deconfigged_helper
        self.wcs = image_2d_wcs

        # Get the image viewer
        image_viewers = list(deconfigged_helper._app.get_viewers_of_cls('ImvizImageView'))
        assert len(image_viewers) == 1
        self.viewer = image_viewers[0]

        # Set viewer shape
        self.viewer.shape = (400, 400)
        self.viewer.state._set_axes_aspect_ratio(1)

        # Get the table viewer
        self.table_viewer = deconfigged_helper.viewers['Source Catalog Table']._obj.glue_viewer

    def test_highlight_uses_wcs_not_pixel_coords(self):
        """
        Test that highlight marks use WCS conversion, not the catalog's pixel coordinates.

        The catalog's xcentroid/ycentroid are ~1050 (intentionally wrong for this image),
        but the RA/Dec should convert to ~50-80 in the viewer's reference frame.
        """
        toolbar = self.table_viewer.toolbar
        tool = toolbar.tools['jdaviz:table_highlight_selected']
        tool.activate()

        # Check the first 3 rows
        self.table_viewer.widget_table.checked = [0, 1, 2]

        # Get the selection mark
        selection_marks = [m for m in self.viewer.figure.marks
                           if isinstance(m, TableSelectionMark)]
        assert len(selection_marks) == 1
        mark = selection_marks[0]

        # The mark should be visible
        assert mark.visible

        # The mark coordinates should be from WCS conversion (~50-80),
        # NOT from the catalog's pixel coords (~1050)
        # If the bug exists, mark.x would be [1050, 1070, 1030]
        assert np.all(mark.x < 200), (
            f"Mark x coords {mark.x} appear to use catalog pixel coords instead of WCS conversion"
        )
        assert np.all(mark.y < 200), (
            f"Mark y coords {mark.y} appear to use catalog pixel coords instead of WCS conversion"
        )

        # Verify the marks are at the WCS-converted positions
        selected_rows = [0, 1, 2]
        ras = self.catalog['ra'][selected_rows]
        decs = self.catalog['dec'][selected_rows]
        skycoords = SkyCoord(ra=ras, dec=decs)

        # Convert using the viewer's reference data WCS
        expected_pixel = self.viewer.state.reference_data.coords.world_to_pixel(skycoords)
        expected_x, expected_y = expected_pixel[0], expected_pixel[1]

        # Check that mark positions match the WCS-converted positions
        np.testing.assert_array_almost_equal(mark.x, expected_x, decimal=3)
        np.testing.assert_array_almost_equal(mark.y, expected_y, decimal=3)

        toolbar.restore_tools()

    def test_zoom_uses_wcs_not_pixel_coords(self):
        """
        Test that zoom-to-selected uses WCS conversion, not the catalog's pixel coordinates.
        """
        toolbar = self.table_viewer.toolbar
        tool = toolbar.tools['jdaviz:table_zoom_to_selected']
        tool.activate()

        # Check the first 3 rows
        self.table_viewer.widget_table.checked = [0, 1, 2]

        # Apply zoom
        toolbar.tools['jdaviz:table_apply_zoom'].activate()

        # Get the new limits
        new_x_min = self.viewer.state.x_min
        new_x_max = self.viewer.state.x_max
        new_y_min = self.viewer.state.y_min
        new_y_max = self.viewer.state.y_max

        # The view should NOT be zoomed to ~1050 (the wrong pixel coords)
        # It should be zoomed to somewhere in the 0-100 range
        # (the correct WCS-converted coords)
        assert new_x_max < 200, (
            f"Zoom x_max {new_x_max} suggests catalog pixel coords were used instead of WCS"
        )
        assert new_y_max < 200, (
            f"Zoom y_max {new_y_max} suggests catalog pixel coords were used instead of WCS"
        )

        # Verify the WCS-converted coords are within the view
        selected_rows = [0, 1, 2]
        ras = self.catalog['ra'][selected_rows]
        decs = self.catalog['dec'][selected_rows]
        skycoords = SkyCoord(ra=ras, dec=decs)

        # Convert using the viewer's reference data WCS
        expected_pixel = self.viewer.state.reference_data.coords.world_to_pixel(skycoords)
        expected_x, expected_y = expected_pixel[0], expected_pixel[1]

        # All WCS-converted points should be within the view bounds
        for x, y in zip(expected_x, expected_y):
            assert new_x_min <= x <= new_x_max, \
                f"WCS point x={x} outside view bounds [{new_x_min}, {new_x_max}]"
            assert new_y_min <= y <= new_y_max, \
                f"WCS point y={y} outside view bounds [{new_y_min}, {new_y_max}]"


class TestTableViewerToolsPixelLinked:
    """Test table viewer tools with pixel-linked catalogs."""

    @pytest.fixture(autouse=True)
    def setup_method(self, deconfigged_helper, pixel_coord_source_catalog):
        """Set up deconfigged app with image and pixel-coordinate catalog."""
        # Create a simple image (no WCS needed for pixel-linked)
        arr = np.arange(10000).reshape((100, 100))
        ndd = NDData(arr)
        deconfigged_helper.load(ndd, data_label='test_image')

        # Load the pixel-coordinate catalog into a Source Catalog Table viewer
        self.catalog = pixel_coord_source_catalog
        ldr = deconfigged_helper.loaders['object']
        ldr.object = self.catalog
        ldr.format = 'Source Catalog'
        ldr.importer.viewer.create_new = 'Source Catalog Table'
        ldr.importer.col_x.selected = 'x'
        ldr.importer.col_y.selected = 'y'
        ldr.load()

        self._app = deconfigged_helper

        # Get the image viewer
        image_viewers = list(deconfigged_helper._app.get_viewers_of_cls('ImvizImageView'))
        assert len(image_viewers) == 1
        self.viewer = image_viewers[0]

        # Set viewer shape
        self.viewer.shape = (400, 400)
        self.viewer.state._set_axes_aspect_ratio(1)

        # Get the table viewer
        self.table_viewer = deconfigged_helper.viewers['Source Catalog Table']._obj.glue_viewer

    def test_pixel_linked_zoom_applies_correct_limits(self):
        """Test that zoom-to-selected works with pixel-linked catalogs."""
        # Verify we're pixel-linked
        assert self._app._app._align_by == 'pixels'

        toolbar = self.table_viewer.toolbar
        tool = toolbar.tools['jdaviz:table_zoom_to_selected']
        tool.activate()

        # Get initial viewer limits
        initial_limits = (
            self.viewer.state.x_min, self.viewer.state.x_max,
            self.viewer.state.y_min, self.viewer.state.y_max
        )

        # Check some rows (use first 3 catalog sources)
        self.table_viewer.widget_table.checked = [0, 1, 2]

        # Get the apply tool and activate it
        apply_tool = toolbar.tools['jdaviz:table_apply_zoom']
        apply_tool.activate()

        # The viewer limits should have changed
        new_limits = (
            self.viewer.state.x_min, self.viewer.state.x_max,
            self.viewer.state.y_min, self.viewer.state.y_max
        )
        new_x_min, new_x_max, new_y_min, new_y_max = new_limits

        # Check that limits changed (zoomed in to the selected points)
        assert new_limits != initial_limits

        # Verify that the selected pixel coordinates are within the view bounds
        selected_rows = [0, 1, 2]
        xs = [self.catalog['x'][i] for i in selected_rows]
        ys = [self.catalog['y'][i] for i in selected_rows]

        for x, y in zip(xs, ys):
            assert new_x_min <= x <= new_x_max, \
                f"Point x={x} outside view bounds [{new_x_min}, {new_x_max}]"
            assert new_y_min <= y <= new_y_max, \
                f"Point y={y} outside view bounds [{new_y_min}, {new_y_max}]"

    def test_pixel_linked_highlight_marks_appear(self):
        """Test that highlight marks appear with pixel-linked catalogs."""
        # Verify we're pixel-linked
        assert self._app._app._align_by == 'pixels'

        toolbar = self.table_viewer.toolbar
        tool = toolbar.tools['jdaviz:table_highlight_selected']
        tool.activate()

        # Check some rows
        self.table_viewer.widget_table.checked = [0, 2]

        # Check that marks are visible in the image viewer
        marks = [m for m in self.viewer.figure.marks if isinstance(m, PluginScatter)]

        # There should be at least one PluginScatter mark for selection
        assert len(marks) > 0

        # Restore and check marks are cleared
        toolbar.restore_tools()


class TestTableViewerViewerDataColumns:
    """
    Test ``helper.set_viewer_data_columns``: one read-only "Data: <viewer>" column
    per viewer stored on the catalog itself. On row click (in any table viewer
    showing the catalog), each viewer is cleared and repopulated with exactly the
    data in its column. Handled app-level by the CatalogRowLinkManager.
    """

    @pytest.fixture(autouse=True)
    def setup_method(self, deconfigged_helper, image_2d_wcs, spectrum1d,
                     sky_coord_only_source_catalog):
        """Set up deconfigged app with images, spectra, dedicated viewers, and a Table."""
        deconfigged_helper._app.state.dev_mos_loader = True
        # images
        arr = np.arange(10000).reshape((100, 100))
        deconfigged_helper.load(NDData(arr, wcs=image_2d_wcs), data_label='img_a')
        deconfigged_helper.load(NDData(arr + 1, wcs=image_2d_wcs), data_label='img_b')
        # spectra
        deconfigged_helper.load(spectrum1d, format='1D Spectrum', data_label='spec_a')
        deconfigged_helper.load(spectrum1d, format='1D Spectrum', data_label='spec_b')

        # source catalog -> Source Catalog Table viewer (5 rows)
        ldr = deconfigged_helper.loaders['object']
        ldr.object = sky_coord_only_source_catalog
        ldr.format = 'Source Catalog'
        ldr.importer.viewer.create_new = 'Source Catalog Table'
        ldr.load()

        self.app = deconfigged_helper
        self.table_viewer = deconfigged_helper.viewers['Source Catalog Table']._obj.glue_viewer

        dc = deconfigged_helper._app.data_collection
        # resolve the actual data-collection labels (loading may apply a suffix)
        dc_labels = list(dc.labels)
        self.img_a = next(lbl for lbl in dc_labels if lbl.startswith('img_a'))
        self.img_b = next(lbl for lbl in dc_labels if lbl.startswith('img_b'))
        self.spec_a = next(lbl for lbl in dc_labels if lbl.startswith('spec_a'))
        self.spec_b = next(lbl for lbl in dc_labels if lbl.startswith('spec_b'))
        self.catalog_label = next(d.label for d in dc
                                  if (d.meta or {}).get('_importer') == 'SourceCatalogImporter')

        # dedicated target viewers seeded with img_a / spec_a
        vc = deconfigged_helper.new_viewers['Image']
        vc.dataset = self.img_a
        vc.viewer_label = 'Image (2)'
        vc()
        self.image_viewer = deconfigged_helper._app.get_viewer('Image (2)')

        vc = deconfigged_helper.new_viewers['1D Spectrum']
        vc.dataset = self.spec_a
        vc.viewer_label = '1D Spectrum (2)'
        vc()
        self.spec_viewer = deconfigged_helper._app.get_viewer('1D Spectrum (2)')

        self.image_ref = self.image_viewer.reference
        self.spec_ref = self.spec_viewer.reference
        self.image_col = f'Data: {self.image_ref}'
        self.spec_col = f'Data: {self.spec_ref}'

    @property
    def catalog_data(self):
        return self.app._app.data_collection[self.catalog_label]

    def _visible(self, viewer):
        return {layer.layer.label for layer in viewer.layers if layer.visible}

    def test_columns_created_on_catalog_and_readonly(self):
        """A 'Data: <viewer>' column is added to the catalog (and shown in the table)."""
        viewer_data = {
            self.image_ref: [[self.img_b], [], [], [], []],
            self.spec_ref: [[self.spec_a], [], [], [], []],
        }
        names = self.app.set_viewer_data_columns(self.catalog_label, viewer_data)
        assert names == [self.image_col, self.spec_col]

        data = self.catalog_data
        comps = [c.label for c in data.components]
        assert self.image_col in comps
        assert self.spec_col in comps
        # the marker meta records the column -> viewer mapping on the catalog itself
        assert data.meta['_viewer_data_columns'][self.image_col] == self.image_ref
        assert data.meta['_viewer_data_columns'][self.spec_col] == self.spec_ref
        # the columns are visible in the table viewer (same shared Data)
        tv_comps = [c.label for c in self.table_viewer.widget_table.data.components]
        assert self.image_col in tv_comps and self.spec_col in tv_comps
        # read-only: not registered as an editable component in the table viewer
        editable = [x.label for x in list(self.table_viewer.state.editable_components)]
        assert self.image_col not in editable
        assert self.spec_col not in editable

    def test_click_replaces_viewer_contents(self):
        """Clicking a row clears each viewer and shows exactly the data in its column."""
        viewer_data = {
            self.image_ref: [[self.img_b],
                             [self.img_a, self.img_b],
                             [],
                             [self.img_a],
                             []],
            self.spec_ref: [[self.spec_a],
                            [self.spec_b],
                            [self.spec_a, self.spec_b],
                            [],
                            []],
        }
        self.app.set_viewer_data_columns(self.catalog_label, viewer_data)

        # row 0: image shows only img_b (img_a hidden); spectrum shows only spec_a
        self.table_viewer.widget_table.checked = [0]
        assert self._visible(self.image_viewer) == {self.img_b}
        assert self._visible(self.spec_viewer) == {self.spec_a}

        # row 1: image shows both images; spectrum swaps to spec_b
        self.table_viewer.widget_table.checked = [1]
        assert self._visible(self.image_viewer) == {self.img_a, self.img_b}
        assert self._visible(self.spec_viewer) == {self.spec_b}

        # row 2: image column empty -> image cleared; spectrum shows both
        self.table_viewer.widget_table.checked = [2]
        assert self._visible(self.image_viewer) == set()
        assert self._visible(self.spec_viewer) == {self.spec_a, self.spec_b}

    def test_columns_shared_across_table_viewers(self):
        """The columns live on the catalog, so a second table viewer shares them
        (no duplication) and clicking in it drives the same behavior."""
        self.app.set_viewer_data_columns(
            self.catalog_label,
            {self.image_ref: [[self.img_b], [self.img_a], [], [], []]})

        # a second table viewer showing the same catalog
        vc = self.app.new_viewers['Source Catalog Table']
        vc.dataset = self.catalog_label
        vc.viewer_label = 'Source Catalog Table (2)'
        vc()
        table2 = self.app._app.get_viewer('Source Catalog Table (2)')

        # the column exists exactly once on the shared catalog Data
        comps = [c.label for c in self.catalog_data.components]
        assert comps.count(self.image_col) == 1
        # and is visible in the second table viewer too
        assert self.image_col in [c.label for c in table2.widget_table.data.components]

        # A selection in one table must not overwrite another table's active row.
        self.table_viewer.widget_table.checked = [0]
        assert self._visible(self.image_viewer) == {self.img_b}
        table2.widget_table.checked = [1]
        assert self._visible(self.image_viewer) == {self.img_a}
        assert list(self.catalog_data.get_component(self.image_col).data)[:2] == [
            (self.img_b,), (self.img_a,)]

        # clicking in the second table viewer drives the image viewer
        table2.widget_table.checked = [0]
        assert self._visible(self.image_viewer) == {self.img_b}
        table2.widget_table.checked = [1]
        assert self._visible(self.image_viewer) == {self.img_a}

    def test_columns_update_on_data_rename(self):
        """Renaming a referenced dataset updates every 'Data: <viewer>' column."""
        self.app.set_viewer_data_columns(
            self.catalog_label,
            {self.image_ref: [[self.img_a], [self.img_a, self.img_b], [], [], []]})

        self.app._app.rename_data(self.img_a, 'img_a_renamed')

        values = list(self.catalog_data.get_component(self.image_col).data)
        assert values[0] == ('img_a_renamed',)
        assert values[1] == ('img_a_renamed', self.img_b)

        # clicking still resolves and shows the renamed dataset
        self.table_viewer.widget_table.checked = [0]
        assert 'img_a_renamed' in self._visible(self.image_viewer)

    def test_length_mismatch_raises(self):
        """A per-viewer list that does not match the number of rows raises."""
        with pytest.raises(ValueError, match="must have one entry per row"):
            self.app.set_viewer_data_columns(self.catalog_label,
                                             {self.image_ref: [[self.img_b]]})

    def test_invalid_viewer_raises(self):
        """An unknown viewer reference raises a ValueError."""
        with pytest.raises(ValueError, match="Could not find viewer"):
            self.app.set_viewer_data_columns(self.catalog_label,
                                             {'no_such_viewer': [[], [], [], [], []]})

    def test_non_catalog_raises(self):
        """Setting columns on non-catalog data raises a ValueError."""
        with pytest.raises(ValueError, match="is not a source catalog."):
            self.app.set_viewer_data_columns(self.img_a,
                                             {self.image_ref: [[]] * 5})

    def test_viewer_by_object(self):
        """Viewer keys may be viewer objects, not just reference strings."""
        viewer_data = {self.image_viewer: [[self.img_b], [], [], [], []]}
        names = self.app.set_viewer_data_columns(self.catalog_label, viewer_data)
        assert names == [self.image_col]

        self.table_viewer.widget_table.checked = [0]
        assert self._visible(self.image_viewer) == {self.img_b}

    def test_click_resets_zoom_limits(self):
        """Clicking a row resets the viewer zoom limits so the new data fits in view."""
        self.app.set_viewer_data_columns(
            self.catalog_label, {self.image_ref: [[self.img_b], [], [], [], []]})

        # zoom to an off-data region first
        self.image_viewer.state.x_min = -500
        self.image_viewer.state.x_max = -400

        self.table_viewer.widget_table.checked = [0]

        # the limits were reset (no longer the artificial off-data values)
        assert self.image_viewer.state.x_min != -500
        assert self.image_viewer.state.x_max != -400
        assert self.img_b in self._visible(self.image_viewer)


class TestTableViewerTwoWaySync:
    """
    Test two-way sync between the table viewer and non-table viewers.

    * Adding a new viewer auto-creates the corresponding ``Data: <viewer>`` column.
    * Adding/removing data from a viewer updates the active table row.
    """

    @pytest.fixture(autouse=True)
    def setup_method(self, deconfigged_helper, image_2d_wcs, spectrum1d,
                     sky_coord_only_source_catalog):
        deconfigged_helper._app.state.dev_mos_loader = True
        arr = np.arange(10000).reshape((100, 100))
        deconfigged_helper.load(NDData(arr, wcs=image_2d_wcs), data_label='img_a')
        deconfigged_helper.load(NDData(arr + 1, wcs=image_2d_wcs), data_label='img_b')
        deconfigged_helper.load(spectrum1d, format='1D Spectrum', data_label='spec_a')

        ldr = deconfigged_helper.loaders['object']
        ldr.object = sky_coord_only_source_catalog
        ldr.format = 'Source Catalog'
        ldr.importer.viewer.create_new = 'Source Catalog Table'
        ldr.load()

        self.app = deconfigged_helper
        self.table_viewer = deconfigged_helper.viewers['Source Catalog Table']._obj.glue_viewer

        dc = deconfigged_helper._app.data_collection
        dc_labels = list(dc.labels)
        self.img_a = next(lbl for lbl in dc_labels if lbl.startswith('img_a'))
        self.img_b = next(lbl for lbl in dc_labels if lbl.startswith('img_b'))
        self.spec_a = next(lbl for lbl in dc_labels if lbl.startswith('spec_a'))
        self.catalog_label = next(d.label for d in dc
                                  if (d.meta or {}).get('_importer') == 'SourceCatalogImporter')

        # One image viewer created up-front (simulates the user creating it before
        # any row-link columns are registered).
        vc = deconfigged_helper.new_viewers['Image']
        vc.dataset = self.img_a
        vc.viewer_label = 'Image A'
        vc()
        self.image_viewer = deconfigged_helper._app.get_viewer('Image A')
        self.image_ref = self.image_viewer.reference
        self.image_col = f'Data: {self.image_ref}'

    @property
    def catalog_data(self):
        return self.app._app.data_collection[self.catalog_label]

    def _visible(self, viewer):
        return {layer.layer.label for layer in viewer.layers if layer.visible}

    # ------------------------------------------------------------------
    # Direction 1: viewer added → column auto-created
    # ------------------------------------------------------------------

    def test_existing_viewer_gets_column_when_catalog_loaded(self):
        """Image viewer that existed before the catalog gets a Data: column automatically."""
        comps = [c.label for c in self.catalog_data.components]
        assert self.image_col in comps
        assert self.catalog_data.meta['_viewer_data_columns'][self.image_col] == self.image_ref

    def test_new_viewer_creates_column(self):
        """Creating a new viewer auto-adds a Data: column for it on every managed catalog."""
        vc = self.app.new_viewers['Image']
        vc.dataset = self.img_b
        vc.viewer_label = 'Image B'
        vc()
        img_b_viewer = self.app._app.get_viewer('Image B')
        img_b_ref = img_b_viewer.reference
        img_b_col = f'Data: {img_b_ref}'

        comps = [c.label for c in self.catalog_data.components]
        assert img_b_col in comps
        assert self.catalog_data.meta['_viewer_data_columns'][img_b_col] == img_b_ref

    def test_new_viewer_column_initially_empty(self):
        """The auto-created column starts with empty lists for every row."""
        vc = self.app.new_viewers['Image']
        vc.dataset = self.img_b
        vc.viewer_label = 'Image B'
        vc()
        img_b_viewer = self.app._app.get_viewer('Image B')
        col = f'Data: {img_b_viewer.reference}'

        values = list(self.catalog_data.get_component(col).data)
        assert all(v == () for v in values)

    def test_row_select_tool_visible_after_catalog_load(self):
        """TableRowSelect tool becomes visible once the catalog has Data: columns."""
        toolbar = self.table_viewer.toolbar
        toolbar._update_tool_visibilities()
        assert toolbar.tools_data['jdaviz:table_row_select']['visible']

    # ------------------------------------------------------------------
    # Direction 2: viewer layers change → active row updated
    # ------------------------------------------------------------------

    def test_add_data_to_viewer_updates_active_row(self):
        """Adding data to a viewer while a row is active records it in the table."""
        # Activate row 0
        self.table_viewer.widget_table.checked = [0]

        # Add img_b to the image viewer (img_a already there from fixture)
        self.app._app.add_data_to_viewer(self.image_ref, self.img_b)

        values = list(self.catalog_data.get_component(self.image_col).data)
        assert self.img_b in values[0]

    def test_no_update_without_active_row(self):
        """Viewer layer changes are ignored when no row is checked."""
        # Ensure no row is checked
        self.table_viewer.widget_table.checked = []

        self.app._app.add_data_to_viewer(self.image_ref, self.img_b)

        values = list(self.catalog_data.get_component(self.image_col).data)
        # Row 0 should still be empty (no active row was set)
        assert values[0] == ()

    def test_layer_change_updates_only_active_row(self):
        """Only the checked row is updated; other rows stay empty."""
        # Activate row 2
        self.table_viewer.widget_table.checked = [2]

        self.app._app.add_data_to_viewer(self.image_ref, self.img_b)

        values = list(self.catalog_data.get_component(self.image_col).data)
        assert self.img_b in values[2]
        assert values[0] == ()
        assert values[1] == ()


class TestTableViewerImageFirstWorkflow:
    """
    Regression test: load image (creates image viewer) first, then load catalog
    (creates table viewer).  Columns should be auto-created and TableRowSelect
    should become visible without any manual set_viewer_data_columns call.
    """

    @pytest.fixture(autouse=True)
    def setup_method(self, deconfigged_helper, image_2d_wcs,
                     sky_coord_only_source_catalog):
        deconfigged_helper._app.state.dev_mos_loader = True
        # 1. Load image first — creates the image viewer
        arr = np.arange(10000).reshape((100, 100))
        deconfigged_helper.load(NDData(arr, wcs=image_2d_wcs), data_label='img_a')

        # Grab the auto-created image viewer
        image_viewers = list(
            deconfigged_helper._app.get_viewers_of_cls('ImvizImageView'))
        assert len(image_viewers) >= 1
        self.image_viewer = image_viewers[0]
        self.image_ref = self.image_viewer.reference

        # 2. Load catalog second — creates the table viewer and the manager
        ldr = deconfigged_helper.loaders['object']
        ldr.object = sky_coord_only_source_catalog
        ldr.format = 'Source Catalog'
        ldr.importer.viewer.create_new = 'Source Catalog Table'
        ldr.load()

        self.app = deconfigged_helper
        self.table_viewer = deconfigged_helper.viewers['Source Catalog Table']._obj.glue_viewer
        dc = deconfigged_helper._app.data_collection
        self.catalog_label = next(d.label for d in dc
                                  if (d.meta or {}).get('_importer') == 'SourceCatalogImporter')
        self.image_col = f'Data: {self.image_ref}'

    @property
    def catalog_data(self):
        return self.app._app.data_collection[self.catalog_label]

    def test_column_auto_created_for_existing_image_viewer(self):
        """The image viewer that existed before the catalog gets a Data: column."""
        comps = [c.label for c in self.catalog_data.components]
        assert self.image_col in comps

    def test_row_select_tool_visible(self):
        """TableRowSelect tool is visible after the catalog is loaded."""
        self.table_viewer.toolbar._update_tool_visibilities()
        assert self.table_viewer.toolbar.tools_data['jdaviz:table_row_select']['visible']


class TestTableViewerLateCatalogAttachWorkflow:
    """
    Regression test: load catalog into a non-table viewer first, then create a
    table viewer later. Columns should be backfilled when the table receives
    the catalog data.
    """

    @pytest.fixture(autouse=True)
    def setup_method(self, deconfigged_helper, image_2d_wcs,
                     sky_coord_only_source_catalog):
        deconfigged_helper._app.state.dev_mos_loader = True
        # 1. Load image first so there is an existing non-table viewer.
        arr = np.arange(10000).reshape((100, 100))
        deconfigged_helper.load(NDData(arr, wcs=image_2d_wcs), data_label='img_a')

        image_viewers = list(deconfigged_helper._app.get_viewers_of_cls('ImvizImageView'))
        assert len(image_viewers) >= 1
        self.image_viewer = image_viewers[0]
        self.image_ref = self.image_viewer.reference

        # 2. Load catalog to a non-table viewer (Scatter), so no table exists yet.
        ldr = deconfigged_helper.loaders['object']
        ldr.object = sky_coord_only_source_catalog
        ldr.format = 'Source Catalog'
        ldr.importer.viewer.create_new = 'Scatter'
        ldr.load()

        self.app = deconfigged_helper
        dc = deconfigged_helper._app.data_collection
        self.catalog_label = next(d.label for d in dc
                                  if (d.meta or {}).get('_importer') == 'SourceCatalogImporter')
        self.image_col = f'Data: {self.image_ref}'

        # 3. Create table viewer later and attach the already-loaded catalog.
        vc = self.app.new_viewers['Source Catalog Table']
        vc.dataset = self.catalog_label
        vc.viewer_label = 'Source Catalog Table (late)'
        vc()
        self.table_viewer = self.app._app.get_viewer('Source Catalog Table (late)')

    @property
    def catalog_data(self):
        return self.app._app.data_collection[self.catalog_label]

    def test_column_backfilled_when_table_added_later(self):
        """A Data: column is created when the table viewer later receives the catalog."""
        comps = [c.label for c in self.catalog_data.components]
        assert self.image_col in comps
        assert self.catalog_data.meta['_viewer_data_columns'][self.image_col] == self.image_ref

    def test_row_select_tool_visible_after_late_attach(self):
        """TableRowSelect tool becomes visible once late-attached columns are backfilled."""
        self.table_viewer.toolbar._update_tool_visibilities()
        assert self.table_viewer.toolbar.tools_data['jdaviz:table_row_select']['visible']


class TestTableRowSelectToolBehavior:
    """
    Tests for TableRowSelect-specific behaviors:
    - The tool should not show as active (orange) while another tool is in override mode.
    - The single active row is preserved across tool switches.
    """

    @pytest.fixture(autouse=True)
    def setup_method(self, deconfigged_helper, image_2d_wcs, sky_coord_only_source_catalog):
        deconfigged_helper._app.state.dev_mos_loader = True
        arr = np.arange(10000).reshape((100, 100))
        deconfigged_helper.load(NDData(arr, wcs=image_2d_wcs), data_label='img_a')

        # Catalog loaded after image so auto-columns are created
        ldr = deconfigged_helper.loaders['object']
        ldr.object = sky_coord_only_source_catalog
        ldr.format = 'Source Catalog'
        ldr.importer.viewer.create_new = 'Source Catalog Table'
        ldr.load()

        self.app = deconfigged_helper
        self.table_viewer = deconfigged_helper.viewers['Source Catalog Table']._obj.glue_viewer
        self.toolbar = self.table_viewer.toolbar

    def test_row_select_not_active_during_override(self):
        """TableRowSelect should not be the active tool while another tool is in override mode."""
        # TableRowSelect should be the default active tool
        self.toolbar._update_tool_visibilities()
        assert self.toolbar.active_tool_id == 'jdaviz:table_row_select'

        # Activate a selection tool (override mode)
        self.toolbar.tools['jdaviz:table_highlight_selected'].activate()

        # In override mode the active_tool_id must NOT be table_row_select;
        # the button should therefore not appear orange
        assert self.toolbar.tool_override_mode != ''
        assert self.toolbar.active_tool_id != 'jdaviz:table_row_select'

    def test_default_row_select_can_be_toggled_off(self):
        """Clicking the active default tool should allow no tool to remain active."""
        self.toolbar._update_tool_visibilities()
        assert self.toolbar.active_tool_id == 'jdaviz:table_row_select'

        # Simulate clicking the active default checkable tool again.
        self.toolbar.active_tool_id = None
        assert self.toolbar.active_tool_id is None

        # Visibility refreshes should not force the default back on.
        self.toolbar._update_tool_visibilities()
        assert self.toolbar.active_tool_id is None

    def test_default_row_select_toggle_via_select_tool_api(self):
        """Programmatic toolbar-button click should allow toggling default tool off."""
        self.toolbar._update_tool_visibilities()
        assert self.toolbar.active_tool_id == 'jdaviz:table_row_select'

        # Simulate clicking the currently-active toolbar button again.
        self.toolbar.select_tool('jdaviz:table_row_select')

        # Expected behavior: default checkable tool can be toggled off.
        assert self.toolbar.active_tool_id is None

    def test_default_row_select_can_be_toggled_off_with_reentrant_visibility_update(self):
        """Deactivation side effects should not re-enable default tool during same toggle."""
        self.toolbar._update_tool_visibilities()
        assert self.toolbar.active_tool_id == 'jdaviz:table_row_select'

        tool = self.toolbar.tools['jdaviz:table_row_select']
        original_deactivate = tool.deactivate

        def _deactivate_with_visibility_refresh(*args, **kwargs):
            original_deactivate(*args, **kwargs)
            # Simulate a side effect during deactivate() that triggers toolbar refresh.
            self.toolbar._update_tool_visibilities()

        tool.deactivate = _deactivate_with_visibility_refresh
        try:
            self.toolbar.active_tool_id = None
            assert self.toolbar.active_tool_id is None
        finally:
            tool.deactivate = original_deactivate

    def test_active_row_restored_after_override(self):
        """The single checked row is preserved when another tool temporarily takes over."""
        # Start with TableRowSelect as default, select row 2
        self.toolbar._update_tool_visibilities()
        self.table_viewer.widget_table.checked = [2]
        assert self.table_viewer.widget_table.checked == [2]

        # Activate the highlight tool (which uses multi-select checkboxes)
        self.toolbar.tools['jdaviz:table_highlight_selected'].activate()

        # Simulate user checking additional rows during highlight mode
        self.table_viewer.widget_table.checked = [0, 1, 4]

        # Close the override tool → TableRowSelect should re-activate
        self.toolbar.restore_tools()

        # The original single-row selection (row 2) must be restored
        assert self.table_viewer.widget_table.checked == [2]

    def test_apply_checkmark_falls_back_to_default_tool(self):
        """Clicking the apply checkmark in an override toolbar also falls back to TableRowSelect."""
        self.toolbar._update_tool_visibilities()
        assert self.toolbar.active_tool_id == 'jdaviz:table_row_select'

        # Enter override mode via subset tool (has an apply checkmark)
        self.toolbar.tools['jdaviz:table_subset'].activate()
        assert self.toolbar.tool_override_mode != ''
        assert self.toolbar.active_tool_id != 'jdaviz:table_row_select'

        # Click the apply checkmark (activates the tool directly, as the UI would)
        self.toolbar.tools['jdaviz:table_apply_subset'].activate()

        # Override should be closed and TableRowSelect should be the active tool again
        assert self.toolbar.tool_override_mode == ''
        assert self.toolbar.active_tool_id == 'jdaviz:table_row_select'

    def test_apply_checkmark_restores_active_row(self):
        """After closing an override with the apply checkmark, the saved row is restored."""
        self.toolbar._update_tool_visibilities()
        self.table_viewer.widget_table.checked = [1]

        # Enter subset override mode
        self.toolbar.tools['jdaviz:table_subset'].activate()

        # Use multi-select during subset mode
        self.table_viewer.widget_table.checked = [0, 2, 3]

        # Apply the subset
        self.toolbar.tools['jdaviz:table_apply_subset'].activate()

        # TableRowSelect back with the original row restored
        assert self.toolbar.active_tool_id == 'jdaviz:table_row_select'
        assert self.table_viewer.widget_table.checked == [1]


class TestTableColumnsVisible:
    """Test the 'Visible columns' toolbar tool in the table viewer."""

    @pytest.fixture(autouse=True)
    def setup_method(self, deconfigged_helper, sky_coord_only_source_catalog):
        ldr = deconfigged_helper.loaders['object']
        ldr.object = sky_coord_only_source_catalog
        ldr.format = 'Source Catalog'
        ldr.importer.viewer.create_new = 'Source Catalog Table'
        ldr.load()

        self._app = deconfigged_helper
        self.table_viewer = deconfigged_helper.viewers['Source Catalog Table']._obj.glue_viewer
        self.toolbar = self.table_viewer.toolbar
        self.tool = self.toolbar.tools['jdaviz:table_columns_visible']

    def test_activate_shows_all_columns_selected(self):
        assert self.tool.is_visible() is True

        self.tool.activate()
        assert self.toolbar.tool_override_mode == 'Visible Columns'

        widget = self.toolbar.custom_widget_items[0]
        all_names = [item['value'] for item in widget['items']]
        assert len(all_names) > 1
        assert self.toolbar.custom_widget_selected[0] == all_names
        assert self.table_viewer.state.hidden_components == []

    def test_selection_updates_hidden_components(self):
        self.tool.activate()
        all_names = [item['value'] for item in self.toolbar.custom_widget_items[0]['items']]
        visible = all_names[:1]

        self.toolbar.custom_widget_selected = [visible]

        hidden = [str(c) for c in self.table_viewer.state.hidden_components]
        assert sorted(hidden) == sorted(all_names[1:])

    def test_empty_selection_is_reverted(self):
        self.tool.activate()
        all_names = [item['value'] for item in self.toolbar.custom_widget_items[0]['items']]

        self.toolbar.custom_widget_selected = [[]]

        assert self.table_viewer.state.hidden_components == []
        assert self.toolbar.custom_widget_selected[0] == all_names

    def test_external_state_change_updates_widget(self):
        self.tool.activate()
        components = self.tool._get_components()

        self.table_viewer.state.hidden_components = [components[0]]

        assert str(components[0]) not in self.toolbar.custom_widget_selected[0]

    def test_component_changes_update_widget(self):
        self.tool.activate()
        data = self.table_viewer.widget_table.data
        component = data.main_components[0]

        self.table_viewer.widget_table.vue_rename_column(
            {'column': str(component), 'newName': 'renamed'}
        )
        assert 'renamed' in self.toolbar.custom_widget_selected[0]

        data.add_component(np.ones(data.size), 'added')
        assert 'added' in [item['value'] for item in self.toolbar.custom_widget_items[0]['items']]

        self.table_viewer.widget_table.vue_remove_column({'column': 'added'})
        assert 'added' not in [item['value'] for item in self.toolbar.custom_widget_items[0]['items']]  # noqa

    def test_restore_removes_state_callback(self):
        self.tool.activate()
        self.toolbar.restore_tools()
        assert self.toolbar.tool_override_mode == ''

        # no error and no widget updates after the override is closed
        self.table_viewer.state.hidden_components = self.tool._get_components()[:1]
        assert self.toolbar.custom_widget_items == []


def test_plot_options_table_columns_visible_deprecated(deconfigged_helper,
                                                       sky_coord_only_source_catalog):
    ldr = deconfigged_helper.loaders['object']
    ldr.object = sky_coord_only_source_catalog
    ldr.format = 'Source Catalog'
    ldr.importer.viewer.create_new = 'Source Catalog Table'
    ldr.load()

    po = deconfigged_helper.plugins['Plot Options']
    with pytest.warns(DeprecationWarning, match='Visible columns'):
        po.table_columns_visible
