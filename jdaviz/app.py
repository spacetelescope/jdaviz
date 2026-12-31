import operator
import os
import pathlib
import re
import uuid
import warnings
import ipyvue
from astropy import units as u
from astropy.nddata import NDData, NDDataArray
from astropy.io import fits
from astropy.time import Time
from echo import (CallbackProperty, DictCallbackProperty,
                  ListCallbackProperty, delay_callback)
import numpy as np
from glue.config import data_translator, settings as glue_settings
from glue.core import HubListener
from glue.core.link_helpers import LinkSame, LinkSameWithUnits
from glue.core.message import (DataCollectionAddMessage,
                               DataCollectionDeleteMessage,
                               SubsetCreateMessage,
                               SubsetUpdateMessage,
                               SubsetDeleteMessage)
from glue.core.roi import CircularROI, CircularAnnulusROI, EllipticalROI, RectangularROI
from glue.core.state_objects import State
from glue.core.subset import (RangeSubsetState, RoiSubsetState,
                              CompositeSubsetState, InvertState)
from glue.core.units import unit_converter
from glue_astronomy.spectral_coordinates import SpectralCoordinates
from glue_astronomy.translators.regions import roi_subset_state_to_region
from glue_jupyter.app import JupyterApplication
from glue_jupyter.common.toolbar_vuetify import read_icon
from echo.vue import autoconnect_callbacks_to_vue
from ipypopout import PopoutButton
from ipyvuetify import VuetifyTemplate, theme as vuetify_theme
from ipywidgets import Layout, widget_serialization
from traitlets import Dict, Bool, Int, List, Unicode, Any
from specutils import Spectrum, SpectralRegion
from specutils.utils.wcs_utils import SpectralGWCS

from jdaviz import __version__
from jdaviz import style_registry
from jdaviz.core.config import read_configuration, get_configuration
from jdaviz.core.custom_regions import RangeRegion
from jdaviz.core.events import (LoadDataMessage, NewViewerMessage, AddDataMessage,
                                DataRenamedMessage, SnackbarMessage, RemoveDataMessage,
                                SubsetRenameMessage, ViewerAddedMessage, ViewerRemovedMessage,
                                ViewerRenamedMessage, ChangeRefDataMessage,
                                IconsUpdatedMessage, LayersFinalizedMessage)
from jdaviz.core.loaders.resolvers.file.file import PresetFileResolver
from jdaviz.core.loaders.resolvers.object.object import PresetObjectResolver
from jdaviz.core.loaders.resolvers.url.url import PresetURLResolver
from jdaviz.core.registries import (tool_registry, tray_registry,
                                    viewer_registry, viewer_creator_registry,
                                    data_parser_registry, loader_resolver_registry)
from jdaviz.core.tools import ICON_DIR
from jdaviz.utils import (SnackbarQueue, alpha_index, alpha_index_to_int, data_has_valid_wcs,
                          layer_is_table_data, layer_is_2d_spectrum, MultiMaskSubsetState,
                          _wcs_only_label, get_spatial_wcs,
                          viewer_supports_orientation, viewer_orientation_ndim)
from jdaviz.core.custom_units_and_equivs import SPEC_PHOTON_FLUX_DENSITY_UNITS, enable_spaxel_unit
from jdaviz.core.viewer_layout import (ViewerLayoutError, add_viewer, remove_viewer,
                                       rename_viewer, validate_and_normalize)
from jdaviz.core.unit_conversion_utils import (is_unit_per_solid_angle,
                                               all_flux_unit_conversion_equivs,
                                               combine_flux_and_angle_units,
                                               flux_unit_conversion,
                                               spectral_unit_conversion,
                                               supported_sq_angle_units,
                                               viewer_flux_conversion_equivalencies)

__all__ = ['PrivateApplication', 'ALL_JDAVIZ_CONFIGS', 'UnitConverterWithSpectral']

enable_spaxel_unit()

# This shows up repeatedly when doing many operations, I think it's reasonable to disable it
warnings.filterwarnings('ignore', message="The unit 'Angstrom' has been deprecated"
                        "in the VOUnit standard")

# Configuration containers that hold structural children become splits.
SPLIT_TYPES = dict(row='row', col='column', stack='column')
EXT_TYPES = dict(flux=['flux', 'sci'],
                 uncert=['ivar', 'err', 'var', 'uncert'],
                 mask=['mask', 'dq'])
ALL_JDAVIZ_CONFIGS = ['cubeviz', 'specviz', 'specviz2d', 'mosviz', 'imviz']


@unit_converter('custom-jdaviz')
class UnitConverterWithSpectral:
    def equivalent_units(self, data, cid, units):
        if (data.meta.get('_importer') == 'ImageImporter' and
                u.Unit(data.get_component(cid).units).physical_type == 'surface brightness'):
            all_flux_units = SPEC_PHOTON_FLUX_DENSITY_UNITS + ['ct']
            angle_units = supported_sq_angle_units()
            all_sb_units = combine_flux_and_angle_units(all_flux_units, angle_units)

            list_of_units = set(list(map(str, u.Unit(units).find_equivalent_units(
                include_prefix_units=True))) + all_flux_units + all_sb_units
                )
        elif cid.label in ("flux"):
            eqv = u.spectral_density(1 * u.m)  # Value does not matter here.
            all_flux_units = SPEC_PHOTON_FLUX_DENSITY_UNITS + ['ct']
            angle_units = supported_sq_angle_units()
            all_sb_units = combine_flux_and_angle_units(all_flux_units, angle_units)

            # list of all possible units for spectral y axis, independent of data loaded
            #
            list_of_units = set(list(map(str, u.Unit(units).find_equivalent_units(
                include_prefix_units=True, equivalencies=eqv))) + all_flux_units + all_sb_units
                )
        else:  # spectral axis
            # prefer Hz over Bq and um over micron
            exclude = {'Bq', 'micron'}
            list_of_units = set(list(map(str, u.Unit(units).find_equivalent_units(
                include_prefix_units=True, equivalencies=u.spectral())))) - exclude
        return list_of_units

    def to_unit(self, data, cid, values, original_units, target_units):
        # Given a glue data object (data), a component ID (cid), the values
        # to convert, and the original and target units of the values, this method
        # should return the converted values. Note that original_units
        # gives the units of the values array, which might not be the same
        # as the original native units of the component in the data.

        if cid.label == 'Pixel Axis 0 [z]' and target_units == '':
            # handle ramps loaded into Rampviz by avoiding conversion
            # of the groups axis:
            return values
        elif (data.meta.get('_importer') == 'ImageImporter' and
              u.Unit(data.get_component(cid).units).physical_type == 'surface brightness'):
            # handle surface brightness units in image-like data
            equivs = all_flux_unit_conversion_equivs(pixar_sr=data.meta.get('_pixel_scale_factor'))
            return flux_unit_conversion(values, original_units, target_units,
                                        equivs, with_unit=False)
        elif cid.label in ("flux"):
            try:
                spec = data.get_object(cls=Spectrum)
            except RuntimeError:
                data = data.get_object(cls=NDDataArray)
                spec = Spectrum(flux=data.data * u.Unit(original_units))
            # equivalencies for flux/surface brightness conversions
            viewer_equivs = viewer_flux_conversion_equivalencies(values, spec)
            return flux_unit_conversion(values, original_units, target_units,
                                        viewer_equivs, with_unit=False)
        else:  # spectral axis
            return spectral_unit_conversion(values, original_units, target_units)


# Set default opacity for data layers to 1 instead of 0.8 in
# some glue-core versions
glue_settings.DATA_ALPHA = 1

# Enable spectrum unit conversion.
glue_settings.UNIT_CONVERTER = 'custom-jdaviz'

custom_components = {'j-tooltip': 'components/tooltip.vue',
                     'splitpanes': 'temp_components/splitpanes.vue',
                     'pane': 'temp_components/pane.vue',
                     'j-viewer-layout': 'components/viewer_layout.vue',
                     'j-flex-row': 'components/flex_row.vue',
                     'j-external-link': 'components/external_link.vue',
                     'j-docs-link': 'components/docs_link.vue',
                     'j-layer-viewer-icon': 'components/layer_viewer_icon.vue',
                     'j-layer-viewer-icon-stylized': 'components/layer_viewer_icon_stylized.vue',
                     'j-loader-panel': 'components/loader_panel.vue',
                     'j-new-viewer-panel': 'components/new_viewer_panel.vue',
                     'j-loader': 'components/loader.vue',
                     'j-viewer-creator': 'components/viewer_creator.vue',
                     'j-tray-plugin': 'components/tray_plugin.vue',
                     'j-play-pause-widget': 'components/play_pause_widget.vue',
                     'j-plugin-section-header': 'components/plugin_section_header.vue',
                     'j-number-uncertainty': 'components/number_uncertainty.vue',
                     'j-plugin-popout': 'components/plugin_popout.vue',
                     'j-multiselect-toggle': 'components/multiselect_toggle.vue',
                     'j-subset-icon': 'components/subset_icon.vue',
                     'j-plugin-live-results-icon': 'components/plugin_live_results_icon.vue',
                     'j-child-layer-icon': 'components/child_layer_icon.vue',
                     'j-about-menu': 'components/about_menu.vue',
                     'j-custom-toolbar-toggle': 'components/custom_toolbar_toggle.vue',
                     'j-loader-banner-messages': 'components/loader_banner_messages.vue',
                     'loader-import-button': 'components/loader_import_button.vue',
                     'plugin-previews-temp-disabled': 'components/plugin_previews_temp_disabled.vue',  # noqa
                     'plugin-table': 'components/plugin_table.vue',
                     'plugin-select': 'components/plugin_select.vue',
                     'plugin-select-filter': 'components/plugin_select_filter.vue',
                     'plugin-dataset-select': 'components/plugin_dataset_select.vue',
                     'plugin-subset-select': 'components/plugin_subset_select.vue',
                     'plugin-viewer-select': 'components/plugin_viewer_select.vue',
                     'plugin-viewer-create-new': 'components/plugin_viewer_create_new.vue',
                     'plugin-layer-select': 'components/plugin_layer_select.vue',
                     'plugin-layer-select-tabs': 'components/plugin_layer_select_tabs.vue',
                     'plugin-editable-select': 'components/plugin_editable_select.vue',
                     'plugin-inline-select': 'components/plugin_inline_select.vue',
                     'plugin-inline-select-item': 'components/plugin_inline_select_item.vue',
                     'plugin-switch': 'components/plugin_switch.vue',
                     'plugin-action-button': 'components/plugin_action_button.vue',
                     'plugin-add-results': 'components/plugin_add_results.vue',
                     'plugin-auto-label': 'components/plugin_auto_label.vue',
                     'plugin-file-import-select': 'components/plugin_file_import_select.vue',
                     'plugin-slider': 'components/plugin_slider.vue',
                     'plugin-color-picker': 'components/plugin_color_picker.vue',
                     'plugin-input-header': 'components/plugin_input_header.vue',
                     'plugin-loaders-panel': 'components/plugin_loaders_panel.vue',
                     'glue-state-sync-wrapper': 'components/glue_state_sync_wrapper.vue',
                     'glue-state-select': 'components/glue_state_select.vue',
                     'data-menu-add': 'components/data_menu_add.vue',
                     'data-menu-remove': 'components/data_menu_remove.vue',
                     'data-menu-subset-edit': 'components/data_menu_subset_edit.vue',
                     'hover-api-hint': 'components/hover_api_hint.vue',
                     'j-api-hint': 'components/api_hint_text.vue',
                     'j-rename-text': 'components/j_rename_text.vue'}

# Register the Vue components from their single-file component sources.
for name, path in custom_components.items():
    ipyvue.register_component_from_file(None, name,
                                        os.path.join(os.path.dirname(__file__), path))


vuetify_theme.themes.light.primary = "#00617E"
vuetify_theme.themes.light.secondary = "#007DA4"
vuetify_theme.themes.light.error = '#FF5252'
vuetify_theme.themes.light.info = '#205F76'
vuetify_theme.themes.light.success = '#4CAF50'
vuetify_theme.themes.light.warning = '#FFC107'
vuetify_theme.themes.light.custom_theme_colors = {
    'toolbar': "#003B4D",
    'accent': "#C75109",
    'turquoise': "#007BA1",
    'lightblue': "#E3F2FD",
    'spinner': "#163C4C",
    'gray': '#F8F8F8',
    'active': '#C75109',
    'viewer_toolbar': '#205f76',
}

vuetify_theme.themes.dark.primary = "#53CBFF"
vuetify_theme.themes.dark.secondary = "#007DA4"
vuetify_theme.themes.dark.error = '#FF5252'
vuetify_theme.themes.dark.info = '#205F76'
vuetify_theme.themes.dark.success = '#4CAF50'
vuetify_theme.themes.dark.warning = '#FFC107'
vuetify_theme.themes.dark.custom_theme_colors = {
    'toolbar': "#153A4B",
    'accent': "#FF9D42",
    'turquoise': "#007BA1",
    'lightblue': "#E3F2FD",
    'spinner': "#ACE1FF",
    'gray': '#141414',
    'active': '#C75109',
    'viewer_toolbar': '#205f76',
}

style_registry.add((__file__, 'main_styles.vue'))


class ApplicationState(State):
    """
    The application state object contains all the current front-end state,
    including the loaded data name references, the active viewers, plugins,
    and layout.

    This state object allows for nested callbacks in mutable objects like
    dictionaries and makes it so incremental changes to nested values
    propagate to the traitlet in order to trigger a UI re-render.
    """
    drawer_content = CallbackProperty(
        '', docstring="Content shown in the tray drawer.")
    add_subtab = CallbackProperty(
        0, docstring="Index of the active subtab in the add sidebar.")
    settings_subtab = CallbackProperty(
        0, docstring="Index of the active subtab in the settings sidebar.")
    info_subtab = CallbackProperty(
        0, docstring="Index of the active subtab in the info sidebar.")
    jdaviz_version = CallbackProperty(
        __version__, docstring="Version of Jdaviz.")
    downstream_packages = ListCallbackProperty(
        docstring="List of downstream packages registered with this app instance.")
    global_search = CallbackProperty(
        '', docstring="Global search string.")
    global_search_menu = CallbackProperty(
        False, docstring="Whether to show the global search menu.")
    show_toolbar_buttons = CallbackProperty(
        True, docstring="Whether to show app-level toolbar buttons (left of sidebar menu button).")
    show_api_hints = CallbackProperty(
        False, docstring="Whether to show API hints.")
    in_notebook = CallbackProperty(
        False, docstring="Whether the app is running in a notebook (Jupyter) context")
    subset_mode_create = CallbackProperty(
        False, docstring="Whether to create a new subset.")

    snackbar = DictCallbackProperty({
        'show': False,
        'test': "",
        'color': None,
        'timeout': 3000,
        'loading': False
    }, docstring="State of the quick toast messages.")

    snackbar_queue = SnackbarQueue()

    settings = DictCallbackProperty({
        'data': {
            'auto_populate': False,
            'parser': None
        },
        'visible': {
            'menu_bar': True,
            'toolbar': True,
            'tray': True,
            'tab_headers': True,
        },
        'dense_toolbar': True,
        # In the context of a remote server, set default values for loader visibility
        # server_is_remote == False -> Usual behavior, show all loaders
        # server_is_remote == True -> Sets default disabled_loaders to exclude loaders
        #   that require local file access or external APIs
        'server_is_remote': False,  # sets some defaults, should be set before loading the config
        'remote_enable_importers': True,  # Legacy setting, kept for backward compatibility
        # List of loader names to exclude from the loaders panel source dropdown.
        # If not provided (None), defaults to excluding loaders that typically require
        # local file access or API support when server_is_remote is True.
        # Set to [] to enable all loaders regardless of server_is_remote.
        'disabled_loaders': None,
        # List of telescope names to exclude from the astroquery loader telescope dropdown.
        # Available telescopes: 'JWST', 'HST', 'SDSS', 'Gaia'
        # Set to [] (default) to enable all telescopes.
        'disabled_astroquery_telescopes': [],
        # List of URL prefixes to allow in the URL loader.
        # If None (default), any valid URL is allowed.
        # If set to a list, only URLs starting with one of the prefixes will be accepted.
        # Example: ['https://data.example.com/', 'https://archive.science.org/']
        'url_prefix_whitelist': None,
        # Hide the 'url' column in file tables from resolver queries.
        # When True, the url column is kept in the table data (for downloading)
        # but is not shown in the UI and cannot be made visible by the user.
        'hide_file_table_url_column': False,
        'context': {
            'notebook': {
                'max_height': '600px'
            }
        },
        'layout': {
        }
    }, docstring="Top-level application settings.")

    icons = DictCallbackProperty({
        'radialtocheck': read_icon(os.path.join(ICON_DIR, 'radialtocheck.svg'), 'svg+xml'),
        'checktoradial': read_icon(os.path.join(ICON_DIR, 'checktoradial.svg'), 'svg+xml'),
        'nuer': read_icon(os.path.join(ICON_DIR, 'right-east.svg'), 'svg+xml'),
        'nuel': read_icon(os.path.join(ICON_DIR, 'left-east.svg'), 'svg+xml'),
        'api': read_icon(os.path.join(ICON_DIR, 'api.svg'), 'svg+xml'),
        'api-lock': read_icon(os.path.join(ICON_DIR, 'api_lock.svg'), 'svg+xml'),
        'plus-box': read_icon(os.path.join(ICON_DIR, 'plus-box.svg'), 'svg+xml'),
        'content-save': read_icon(os.path.join(ICON_DIR, 'content-save.svg'), 'svg+xml'),
        'cog': read_icon(os.path.join(ICON_DIR, 'cog.svg'), 'svg+xml'),
        'information-outline': read_icon(os.path.join(ICON_DIR, 'information-outline.svg'), 'svg+xml'),  # noqa
        'tune': read_icon(os.path.join(ICON_DIR, 'tune.svg'), 'svg+xml'),
        'selection': read_icon(os.path.join(ICON_DIR, 'selection.svg'), 'svg+xml'),
        'selection-drag': read_icon(os.path.join(ICON_DIR, 'selection-drag.svg'), 'svg+xml'),
    }, docstring="Custom application icons")

    viewer_icons = DictCallbackProperty({}, docstring="Indexed icons (numbers) for viewers across the app")  # noqa
    layer_icons = DictCallbackProperty({}, docstring="Indexed icons (letters) for layers across the app")  # noqa

    # PRs to add to changelog when removing dev_spectral_lines dev-flag:
    # line list database loader: #4305, #4314, #4319, #4330, #4386, #4401, #4619, #4620
    # line list plugin: #4375
    dev_spectral_lines = CallbackProperty(
        False, docstring='Whether to enable developer mode for the Spectral Lines plugin')
    # PRs to add to changelog when removing dev_mos_loader dev-flag: #4357, #4583, #4597
    dev_mos_loader = CallbackProperty(
        False, docstring='Whether to enable developer mode for the MOS loader')

    loader_items = ListCallbackProperty(
        docstring="List of loaders available to the application.")
    loader_selected = CallbackProperty(
        '', docstring="Active loader shown in the loaders panel.")
    new_viewer_items = ListCallbackProperty(
        docstring="List of new viewer items available to the application.")
    new_viewer_selected = CallbackProperty(
        '', docstring="Active new viewer shown in the new viewers panel.")

    data_items = ListCallbackProperty(
        docstring="List of data items parsed from the Glue data collection.")

    tool_items = ListCallbackProperty(
        docstring="Collection of toolbar items displayed in the application.")

    tray_items = ListCallbackProperty(
        docstring="List of plugins displayed in the sidebar tray area.")

    tray_items_open = CallbackProperty(
        [], docstring="The plugin(s) opened in sidebar tray area.")

    tray_items_filter = CallbackProperty(
        '', docstring='User-filter on tray items')

    viewer_layout = DictCallbackProperty(
        {'version': 1, 'root': None},
        docstring="Split and tab layout of the viewer area.")
    viewer_items = ListCallbackProperty(
        docstring="Authoritative flat list of live viewer objects.")

    focus_viewer = CallbackProperty(
        '', docstring="The viewer that is currently in focus mode - or an empty string "
                      "to show the entire app.")

    style_widget = CallbackProperty(
        '', docstring="Jupyter widget that won't be displayed but can apply css to the app"
    )


class PrivateApplication(VuetifyTemplate, HubListener):
    """
    The main application object containing implementing the ipyvue/vuetify
    template instructions for composing the interface.
    """
    _metadata = Dict({"mount_id": "content"}).tag(sync=True)

    template_file = __file__, "app.vue"

    existing_data_in_dc = List([]).tag(sync=True)

    loading = Bool(False).tag(sync=True)
    config = Unicode("").tag(sync=True)
    api_hints_obj = Unicode("").tag(sync=True)  # will use config if not defined
    vdocs = Unicode("").tag(sync=True)
    docs_link = Unicode("").tag(sync=True)
    popout_button = Any().tag(sync=True, **widget_serialization)
    style_registry_instance = Any().tag(sync=True, **widget_serialization)
    invisible_children = List(Any()).tag(sync=True, **widget_serialization)
    # Incremented by _reject_viewer_layout_edit to make the browser roll back a preview.
    viewer_layout_reset = Int(0).tag(sync=True)
    force_open_about = Bool(False).tag(sync=True)

    def __init__(self, configuration=None, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._jdaviz_helper = None
        self.popout_button = PopoutButton(self)
        self.style_registry_instance = style_registry.get_style_registry()

        # Generate a state object for this application to maintain the state of
        #  the user interface.
        self.state = ApplicationState()

        # The application handler stores the state of the data and the
        #  underlying glue infrastructure
        self._application_handler = JupyterApplication(
            settings={'new_subset_on_selection_tool_change': True,
                      'single_global_active_tool': False})

        # Add a reference to this application to the Glue session object. This
        # allows the jdaviz Application object to then be accessed via e.g.
        # viewer.session.jdaviz_app
        self._application_handler.session.jdaviz_app = self

        # Create a dictionary for holding non-ipywidget viewer objects so we
        #  can reference their state easily since glue does not store viewers
        self._viewer_store = {}

        # Flag to indicate a data rename operation is in progress
        # Handlers can check this to skip processing during renames
        self._renaming_data = False
        # Flag to indicate a subset rename operation is in progress
        self._renaming_subset = False

        from jdaviz.core.events import PluginTableAddedMessage, PluginPlotAddedMessage
        self._plugin_tables = {}
        self.hub.subscribe(self, PluginTableAddedMessage,
                           handler=self._on_plugin_table_added)
        self._plugin_plots = {}
        self.hub.subscribe(self, PluginPlotAddedMessage,
                           handler=self._on_plugin_plot_added)

        # Convenient reference of all existing subset names
        self._reserved_labels = set([])

        # Parse the yaml configuration file used to compose the front-end UI
        self.load_configuration(configuration)

        # Connect ApplicationState callback properties to Vue traitlets
        self._autoconnect_state()

        # If true, link data on load. If false, do not link data to speed up
        # data loading
        self.auto_link = kwargs.pop('auto_link', True)

        # Imviz linking
        self._align_by = 'pixels'
        if self.config == "imviz":
            self._wcs_fast_approximation = None

        # Subscribe to messages indicating that a new viewer needs to be
        #  created. When received, information is passed to the application
        #  handler to generate the appropriate viewer instance.
        self.hub.subscribe(self, NewViewerMessage,
                           handler=self._on_new_viewer)

        # Subscribe to messages indicating new data should be loaded into the
        #  application
        self.hub.subscribe(self, LoadDataMessage,
                           handler=lambda msg: self.load_data(msg.path))

        # Subscribe to the event fired when data is added to the application-
        #  level data collection object
        self.hub.subscribe(self, DataCollectionAddMessage,
                           handler=self._on_data_added)

        # Subscribe to the event fired when data is deleted from the
        #  application-level data collection object
        self.hub.subscribe(self, DataCollectionDeleteMessage,
                           handler=self._on_data_deleted)

        # Subscribe to snackbar messages and tie them to the display of the
        #  message box
        self.hub.subscribe(self, SnackbarMessage,
                           handler=self._on_snackbar_message)

        # Internal cache so we don't have to keep calling get_object for the same Data.
        # Key should be (data_label, statistic) and value the translated object.
        self._get_object_cache = {}

        self.hub.subscribe(self, SubsetUpdateMessage,
                           handler=self._on_subset_update_message)
        # These both call _on_layers_changed
        self.hub.subscribe(self, SubsetDeleteMessage,
                           handler=self._on_subset_delete_message)
        self.hub.subscribe(self, SubsetCreateMessage,
                           handler=self._on_subset_create_message)
        self.hub.subscribe(self, SubsetRenameMessage,
                           handler=self._on_subset_rename_message)

        # Store for associations between Data entries:
        self._data_associations = self._init_data_associations()

        # Subscribe to messages that result in changes to the layers
        self.hub.subscribe(self, AddDataMessage,
                           handler=self._on_add_data_message)
        self.hub.subscribe(self, RemoveDataMessage,
                           handler=self._on_layers_changed)

        # Emit messages when icons are updated
        self.state.add_callback('viewer_icons',
                                lambda value: self.hub.broadcast(IconsUpdatedMessage('viewer', value, sender=self)))  # noqa
        self.state.add_callback('layer_icons',
                                lambda value: self.hub.broadcast(IconsUpdatedMessage('layer', value, sender=self)))  # noqa

    def _on_plugin_table_added(self, msg):
        if msg.plugin._plugin_name is None:
            # plugin was instantiated after the app was created, ignore
            return
        key = f"{msg.plugin._plugin_name}: {msg.table._table_name}"
        self._plugin_tables.setdefault(key, msg.table.user_api)

    def _iter_live_plugin_results(self, trigger_data_lbl=None, trigger_subset=None):
        trigger_subset_lbl = trigger_subset.label if trigger_subset is not None else None
        for data in self.data_collection:
            plugin_inputs = data.meta.get('_update_live_plugin_results', None)
            if plugin_inputs is None:
                continue
            data_subs = plugin_inputs.get('_subscriptions', {}).get('data', [])
            subset_subs = plugin_inputs.get('_subscriptions', {}).get('subset', [])
            if (trigger_data_lbl is not None and
                    not np.any([plugin_inputs.get(attr) == trigger_data_lbl
                                for attr in data_subs])):
                # trigger data does not match subscribed data entries
                continue
            if trigger_subset_lbl is not None:
                if not np.any([plugin_inputs.get(attr) == trigger_subset_lbl
                               for attr in subset_subs]):
                    # trigger subset does not match subscribed subsets
                    continue
                if not np.any([plugin_inputs.get(attr) == trigger_subset.data.label
                               for attr in data_subs]):
                    # trigger parent data of subset does not match subscribed data entries
                    continue
            yield (data, plugin_inputs)

    def _update_live_plugin_results(self, trigger_data_lbl=None, trigger_subset=None):
        for data, plugin_inputs in self._iter_live_plugin_results(trigger_data_lbl, trigger_subset):
            # update and overwrite data
            # make a new instance of the plugin to avoid changing any UI settings
            plg = self._jdaviz_helper.plugins.get(data.meta.get('plugin'))._obj.new()
            if not plg.supports_auto_update:
                raise NotImplementedError(f"{data.meta.get('plugin')} does not support live-updates")  # noqa
            plg.user_api.from_dict(plugin_inputs)
            # keep auto-updating, even if the option is hidden from the user API
            # (can remove this line if auto_update is exposed to the user API in the future)
            plg.add_results.auto_update_result = True
            try:
                plg()
            except Exception as e:
                self.hub.broadcast(SnackbarMessage(
                    f"Auto-update for {plugin_inputs['add_results']['label']} failed: {e}",
                    sender=self, color="error"))

    def _remove_live_plugin_results(self, trigger_data_lbl=None, trigger_subset=None):
        for data, plugin_inputs in self._iter_live_plugin_results(trigger_data_lbl, trigger_subset):
            self.hub.broadcast(SnackbarMessage(
                f"Removing {data.label} due to deletion of {trigger_subset.label if trigger_subset is not None else trigger_data_lbl}",  # noqa
                sender=self, color="warning"))
            self.data_item_remove(data.label)

    def _on_add_data_message(self, msg):
        self._on_layers_changed(msg)
        self._update_live_plugin_results(trigger_data_lbl=msg.data.label)

    def _on_subset_update_message(self, msg):
        # NOTE: print statements in here will require the viewer output_widget
        self._clear_object_cache(msg.subset.label)
        if msg.attribute == 'subset_state':
            self._update_live_plugin_results(trigger_subset=msg.subset)

    def _on_subset_delete_message(self, msg):
        self._remove_live_plugin_results(trigger_subset=msg.subset)
        if msg.subset.label in self._reserved_labels:
            # This might already be gone in test teardowns
            self._reserved_labels.remove(msg.subset.label)
        self._on_layers_changed(msg)

    def _on_subset_create_message(self, msg):
        self._reserved_labels.add(msg.subset.label)
        self._on_layers_changed(msg)

    def _on_subset_rename_message(self, msg):
        # Update _reserved_labels when a subset is renamed
        # msg has old_label and new_label attributes
        if msg.old_label in self._reserved_labels:
            self._reserved_labels.remove(msg.old_label)
        self._reserved_labels.add(msg.new_label)

        # Update metadata in all data entries that reference the old subset label
        # This ensures auto-update tracking continues after subset renaming
        for data in self.data_collection:
            self._update_live_plugin_results_metadata(data, msg.old_label, msg.new_label, 'subset')

    def _on_plugin_plot_added(self, msg):
        if msg.plugin._plugin_name is None:
            # plugin was instantiated after the app was created, ignore
            return
        key = f"{msg.plugin._plugin_name}: {msg.plot._plot_name}"
        self._plugin_plots.setdefault(key, msg.plot.user_api)

    @property
    def hub(self):
        """
        Reference to the stored application handler `~glue.core.hub.Hub` instance
        for the application.
        """
        return self._application_handler.data_collection.hub

    @property
    def session(self):
        """
        Reference to the stored `~glue.core.session.Session` instance
        maintained by Glue for this application.
        """
        return self._application_handler.session

    @property
    def data_collection(self):
        """
        Reference to the stored `~glue.core.data_collection.DataCollection` instance,
        used to maintain the the data objects that been loaded into the application
        this session.
        """
        return self._application_handler.data_collection

    def _add_style(self, path):
        """
        Appends an addition vue file containing a <style> tag that will be applied on top of the
        style defined in ``main_styles.vue``.  This is useful for config-specific or downstream
        styling at the app-level.

        Parameters
        ----------
        path : str or tuple
            Path to a ``.vue`` file containing style rules to inject into the app.
        """
        style_registry.add(path)

    def _on_snackbar_message(self, msg):
        """
        Displays a toast message with an editable message that be dismissed
        manually or will dismiss automatically after a timeout.

        Whether the message shows as a snackbar popup is controlled by
        ``logger_plg.verbosity``,
        whether the message is added to the history log is controlled by
        ``logger_plg.history_verbosity``.

        Parameters
        ----------
        msg : `~glue.core.SnackbarMessage`
            The Glue snackbar message containing information about displaying
            the message box.
        """
        # https://material-ui.com/customization/palette/ provides these options:
        #   success, info, warning, error, secondary, primary
        # We have these options:
        #   debug, info, warning, error
        # Therefore:
        # * debug is not used, it is more for the future if we also have a logger.
        # * info lets everything through
        # * success, secondary, and primary are treated as info (not sure what they are used for)
        # * None is also treated as info (when color is not set)
        logger_plg = self._jdaviz_helper.plugins.get('Logger', None)
        logger_plg._obj.queue_message(msg, msg.color)

    def _on_layers_changed(self, msg):
        if hasattr(msg, 'data'):
            layer_name = msg.data.label
            is_wcs_only = msg.data.meta.get(_wcs_only_label, False)
            is_not_child = self._get_assoc_data_parent(layer_name) is None
            children_layers = self._get_assoc_data_children(layer_name)

        elif hasattr(msg, 'subset'):
            # We don't need to reprocess the subset for every data collection entry
            if msg.subset.data != self.data_collection[0]:
                return
            layer_name = msg.subset.label
            is_wcs_only = False
            is_not_child = True
            children_layers = []
        else:
            raise NotImplementedError(f"cannot recognize new layer from {msg}")

        wcs_only_refdata_icon = ''  # blank - might be replaced with custom icon in the future
        # any changes here should also be manually reflected in orientation.vue
        orientation_icons = {'Default orientation': 'mdi-image-outline',
                             'North-up, East-left': 'nuel',
                             'North-up, East-right': 'nuer'}

        if layer_name not in self.state.layer_icons:
            if is_wcs_only:
                from jdaviz.configs.imviz.plugins.orientation.orientation import (
                    cube_wcs_layer_suffix)
                # orientation layers of cube viewers share the icons of their image
                # counterparts (their labels only differ by a suffix)
                icon_name = layer_name.removesuffix(cube_wcs_layer_suffix)
                self.state.layer_icons = {**self.state.layer_icons,
                                          layer_name: orientation_icons.get(icon_name,
                                                                            wcs_only_refdata_icon)}
            elif not is_not_child:
                parent_label = self._get_assoc_data_parent(layer_name)
                parent_icon = self.state.layer_icons.get(parent_label)
                self.state.layer_icons = {
                    **self.state.layer_icons,
                    layer_name: self._next_child_layer_icon(parent_icon)
                }
            else:
                self.state.layer_icons = {
                    **self.state.layer_icons,
                    layer_name: self._next_root_layer_icon()
                }

        # all remaining layers at this point have a parent:
        child_layer_icons = {}
        for layer_name in self.state.layer_icons:
            children_layers = self._get_assoc_data_children(layer_name)
            if children_layers is not None:
                parent_icon = self.state.layer_icons[layer_name]
                for child_layer in children_layers:
                    if child_layer not in self.state.layer_icons:
                        child_layer_icons[child_layer] = self._next_child_layer_icon(
                            parent_icon,
                            layer_icons={**self.state.layer_icons, **child_layer_icons})

        if child_layer_icons:
            self.state.layer_icons = {
                **self.state.layer_icons,
                **child_layer_icons
            }

    def _change_reference_data(self, new_refdata_label, viewer_id=None):
        """
        Change reference data to Data with ``data_label``.
        This does not work on data without WCS.
        """
        if self.config not in ('imviz', 'deconfigged'):
            # this method is only meant for Imviz for now
            return

        if viewer_id is None:
            if hasattr(self._jdaviz_helper, 'default_viewer'):
                viewer = self._jdaviz_helper.default_viewer._obj.glue_viewer
            elif len(self._viewer_store):
                viewer = list(self._viewer_store.values())[0]
            else:
                return
        else:
            viewer = self.get_viewer(viewer_id)

        if not hasattr(viewer, '_get_center_skycoord'):
            return

        old_refdata = viewer.state.reference_data

        if old_refdata is not None and ((new_refdata_label == old_refdata.label)
                                        or (old_refdata.coords is None)):
            # if there's no refdata change nor WCS, don't do anything:
            return

        if old_refdata is None:
            return

        new_refdata = self.data_collection[new_refdata_label]
        if new_refdata.ndim != viewer_orientation_ndim(viewer):
            # 2D orientation layers only apply to image viewers and 3D ones to cube viewers
            return

        # locate the central coordinate of old refdata in this viewer:
        sky_cen = viewer._get_center_skycoord()

        # estimate FOV in the viewer with old reference data:
        fov_sky_init = viewer._get_fov()

        # make sure new refdata can be selected:
        refdata_choices = [choice.label for choice in viewer.state.ref_data_helper.choices]
        if new_refdata_label not in refdata_choices:
            viewer.state.ref_data_helper.append_data(new_refdata)
        if new_refdata_label not in [lyr.layer.label for lyr in viewer.layers]:
            viewer.add_data(new_refdata)
        viewer.state.ref_data_helper.refresh()

        # set the new reference data in the viewer:
        viewer.state.reference_data = new_refdata

        # also update the viewer item's reference data label:
        viewer_ref = viewer.reference
        viewer_item = self._get_viewer_item(viewer_ref)
        viewer_item['reference_data_label'] = new_refdata.label

        self.hub.broadcast(ChangeRefDataMessage(
            new_refdata,
            viewer,
            viewer_id=viewer.reference,
            old=old_refdata,
            sender=self))

        with delay_callback(viewer.state, 'x_min', 'x_max',
                            'y_min', 'y_max',
                            'zoom_center_x', 'zoom_center_y', 'zoom_radius'):
            if not hasattr(viewer, 'center_on'):
                # viewers without the astrowidgets API (e.g. cube viewers) cannot
                # preserve the zoom/center, so just reset the limits to show all data
                viewer.state.reset_limits()
                return

            if (
                all('_WCS_ONLY' in refdata.meta for refdata in [old_refdata, new_refdata]) and
                viewer.shape is not None
            ):
                # adjust zoom to account for new refdata if both the
                # old and new refdata are WCS-only layers
                # (which also ensures zoom_level is already determined):
                fov_sky_final = viewer._get_fov()
                viewer.zoom(
                    float(fov_sky_final / fov_sky_init)
                )

            # only re-center the viewer if all data layers have WCS:
            has_wcs_per_data = [data_has_valid_wcs(d) for d in viewer.data()]
            if all(has_wcs_per_data):
                # re-center the viewer on previous location.
                viewer.center_on(sky_cen)

    def _link_new_data_by_component_type(self, new_data_label):

        new_data = self.data_collection[new_data_label]

        if new_data.meta.get(_wcs_only_label, False):
            # WCS-only orientation layers are linked exclusively by the Orientation plugin
            return

        # spatial links among images, source catalogs and their orientation layers are
        # managed by the Orientation plugin (orientation_plugin._link_image_data()), so
        # such data is only linked here to other kinds of data (e.g. a 2D image to a cube)
        # NOTE: eventually we may only want to skip for pixel/sky coordinates and allow
        # flux, etc, to link to other data for custom histograms/scatter plots
        orientation_importers = ('ImageImporter', 'SourceCatalogImporter')
        managed_by_orientation = (new_data.meta.get('_importer') in orientation_importers and
                                  'Orientation' in self._jdaviz_helper.plugins)

        new_links = []
        for new_comp in new_data.components:
            comp_type = getattr(new_comp, '_component_type', None)
            is_pixel_comp = self._is_pixel_component(new_comp)

            has_linkable_type = comp_type not in (None, 'unknown')
            if not has_linkable_type and not is_pixel_comp:
                continue

            # Don't link flux to flux in cubes
            if new_comp.label.lower() in ('flux', 'uncertainty', 'mask') and new_data.ndim == 3:
                continue

            found_match = False
            for existing_data in self.data_collection:
                if existing_data.label == new_data_label:
                    continue

                if managed_by_orientation and (
                        existing_data.meta.get('_importer') in orientation_importers or
                        existing_data.meta.get(_wcs_only_label, False)):
                    continue

                # Skip linking WCS angle components between 2D spectra
                # (these can interfere with coordinate transformations)
                # But allow pixel & spectral_axis linking for proper display & subset propagation
                if new_data.ndim == existing_data.ndim == 2:
                    if comp_type == 'angle' or (comp_type and ':angle' in comp_type):
                        continue

                # The pixel axes of a 2D spectrum aren't spatially related to the pixel axes
                # of non-spectral data (e.g. images)
                restrict_pixel_links = (layer_is_2d_spectrum(new_data)
                                        != layer_is_2d_spectrum(existing_data))
                if (restrict_pixel_links and is_pixel_comp
                        and not (comp_type or '').startswith('spectral_axis')):
                    continue

                for existing_comp in existing_data.components:
                    existing_comp_type = getattr(existing_comp, '_component_type', None)
                    existing_is_pixel = self._is_pixel_component(existing_comp)

                    existing_has_linkable_type = existing_comp_type not in (None, 'unknown')
                    if not existing_has_linkable_type and not existing_is_pixel:
                        continue

                    # Create link if component-types match or
                    # if both are pixel components with same label
                    components_match = False
                    if comp_type is not None and comp_type == existing_comp_type:
                        components_match = True
                    elif (is_pixel_comp and existing_is_pixel and
                          new_comp.label == existing_comp.label and
                          'pixel' in (comp_type, existing_comp_type)):
                        # Link pixel components by label for 2D spectra, but only when
                        # at least one side has a generic (non axis-specific) pixel type.
                        # Otherwise, something like 'spectral_axis:pixel' could be linked to an
                        # image via 'x:pixel' just because both are labeled 'Pixel Axis 1 [x]'.
                        components_match = True

                    if components_match:
                        msg_text = f"Creating link {new_data.label}:{new_comp.label}({comp_type}) > {existing_data.label}:{existing_comp.label}({existing_comp_type})"  # noqa
                        msg = SnackbarMessage(text=msg_text,
                                              color='info', sender=self)
                        self.hub.broadcast(msg)

                        link = LinkSameWithUnits(new_comp, existing_comp)

                        new_links.append(link)
                        # only need one link for the new component, reparenting will handle
                        # if that data entry is deleted
                        found_match = True
                        break  # break out of existing_comp loop

                if found_match:
                    break  # break out of existing_data loop

        # Add all new links to the data collection
        if new_links:
            # Use delay_link_manager_update() to batch link updates and prevent
            # widget trait modifications during iteration (which causes RuntimeError
            # in ipywidgets on Python 3.12+)
            with self.data_collection.delay_link_manager_update():
                self.data_collection.add_link(new_links)

    def _link_new_data(self, reference_data=None, data_to_be_linked=None):
        """
        When additional data is loaded, check to see if the spectral axis of
        any components are compatible with already loaded data. If so, link
        them so that they can be displayed on the same profile1D plot.
        """
        if self.config != 'mosviz':
            # automatic linking based on component physical types handled by importers
            return
        elif not self.auto_link:
            return
        elif self.config == 'mosviz' and self.get_viewer('spectrum-viewer').state.reference_data:
            # Mosviz turns auto_link to False in order to batch
            # link the data after they have all been loaded.
            # It then reverts auto_link to True, which means that when
            # plugin data is added from mosviz, it can use the following line
            # to set reference data.
            reference_data = self.get_viewer('spectrum-viewer').state.reference_data.label

        dc = self.data_collection
        # This will need to be changed for cubeviz to support multiple cubes
        default_refdata_index = 0
        if self.config == 'mosviz':
            # In Mosviz, first data is always MOS Table. Use the next data
            default_refdata_index = 1
        elif self.config in ('cubeviz', 'deconfigged'):
            cube_data = None
            for data in dc:
                if 'spectral_axis_index' in data.meta and data.ndim == 3:
                    cube_data = data
                    spectral_axis_index = cube_data.meta['spectral_axis_index']
                    break
        ref_data = dc[reference_data] if reference_data else dc[default_refdata_index]
        linked_data = dc[data_to_be_linked] if data_to_be_linked else dc[-1]

        if self.config in ('cubeviz', 'deconfigged') and linked_data.ndim == 1 and cube_data is not None:  # noqa
            # Don't want to use negative indices in case there are extra components like a mask
            ref_wavelength_component = cube_data.components[spectral_axis_index]
            # May need to update this for specutils 2
            linked_wavelength_component = linked_data.components[1]

            dc.add_link(LinkSame(ref_wavelength_component, linked_wavelength_component))
            return
        elif (linked_data.meta.get('plugin', None) == '3D Spectral Extraction' or
                (linked_data.meta.get('plugin', None) == 'Gaussian Smooth' and
                 linked_data.ndim < 3 and  # Cube linking requires special logic. See below
                 ref_data.ndim < 3)
              ):
            links = [LinkSame(linked_data.components[0], ref_data.components[0]),
                     LinkSame(linked_data.components[1], ref_data.components[1])]

            dc.add_link(links)
            return

        # The glue-astronomy SpectralCoordinates currently seems incompatible with glue
        # WCSLink. This gets around it until there's an upstream fix. Also need to do this
        # for SpectralGWCS in 1D case (pixel linking below handles cubes)
        if (isinstance(linked_data.coords, SpectralCoordinates) or
                isinstance(linked_data.coords, SpectralGWCS) and linked_data.ndim == 1):
            wc_old = ref_data.world_component_ids[ref_data.meta['spectral_axis_index']]
            wc_new = linked_data.world_component_ids[linked_data.meta['spectral_axis_index']]
            # Use delay_link_manager_update() to prevent widget trait modification during iteration
            with self.data_collection.delay_link_manager_update():
                self.data_collection.add_link(LinkSameWithUnits(wc_old, wc_new))
            return

        # NOTE: if Cubeviz ever supports multiple cubes, we might want to reintroduce WCS-linking
        # but will likely need affine approximation for performance

        pc_ref = [str(id).split(" ")[-1][1] for id in ref_data.pixel_component_ids]
        pc_linked = [str(id).split(" ")[-1][1] for id in linked_data.pixel_component_ids]

        links = []

        # This code loops through the returned locations of the x, y, and z
        # axes in the pixel_coordinate_ids of the reference data. It matches
        # the axes with the pixel_coordinate_ids of the linked data and links
        # those axes. There are special rules for linking 2D and 3D data, which
        # is as follows: 2D y to 3D z and 2D x to 3D y, and vice versa in the
        # case of moment map and collapse data because they need to be transposed.
        # See github comment:
        # https://github.com/spacetelescope/jdaviz/pull/1412#discussion_r907630682
        len_linked_pixel = len(linked_data.pixel_component_ids)

        for ind, pixel_coord in enumerate(pc_ref):
            ref_index = ind
            if (len_linked_pixel == 2 and
                    (linked_data.meta.get('plugin', None) in
                     ['Moment Maps', 'Collapse', 'Sonify Data'])):

                if spectral_axis_index in (2, -1):
                    link_to_x = 'z'
                elif spectral_axis_index == 0:
                    link_to_x = 'x'

                if pixel_coord == link_to_x:
                    linked_index = pc_linked.index('x')
                elif pixel_coord == 'y':
                    linked_index = pc_linked.index('y')
                else:
                    continue
            elif len_linked_pixel == 2:
                if pixel_coord == 'z':
                    linked_index = pc_linked.index('y')
                elif pixel_coord == 'y':
                    linked_index = pc_linked.index('x')
                else:
                    continue
            elif pixel_coord in pc_linked:
                linked_index = pc_linked.index(pixel_coord)
            else:
                continue

            links.append(LinkSameWithUnits(ref_data.pixel_component_ids[ref_index],
                                           linked_data.pixel_component_ids[linked_index]))

        dc.add_link(links)

    def load_data(self, file_obj, parser_reference=None, **kwargs):
        """
        Provided a path to a data file, open and parse the data into the
        `~glue.core.data_collection.DataCollection` for this session.

        For some parsers, this also attempts to find WCS links that exist
        between data components.

        Parameters
        ----------
        file_obj : str or file-like
            File object for the data to be loaded.

        parser_reference : str or `None`
            The actual data parser to use. It must already be registered
            to glue's data parser registry. This is mainly for internal use.

        **kwargs : dict
            Additional keywords to be passed into the parser defined by
            ``parser_reference``.

        """
        self.loading = True
        try:
            if isinstance(file_obj, pathlib.Path):
                file_obj = str(file_obj)

            # attempt to get a data parser from the config settings
            parser = None
            data = self.state.settings.get('data', None)
            if parser_reference:
                parser = data_parser_registry.members.get(parser_reference)
            elif data and isinstance(data, dict):
                data_parser = data.get('parser', None)
                if data_parser:
                    parser = data_parser_registry.members.get(data_parser)

            if parser is not None:
                parser(self, file_obj, **kwargs)
            else:
                self._application_handler.load_data(file_obj)

        except Exception:  # Reset state on uncaught errors
            cfg_name = self.state.settings.get('configuration', 'unknown')
            if cfg_name in ('mosviz', ):  # Add more as needed.
                self.data_collection.clear()
            raise
        finally:
            self.loading = False

    def get_viewer(self, viewer_reference):
        """
        Return a `~glue_jupyter.bqplot.common.BqplotBaseView` viewer instance.
        This is *not* an ``IPyWidget``. This is stored here because
        the state of the viewer and data methods that allow add/removing data
        to the viewer exist in a wrapper around the core ``IPyWidget``, which
        is needed to interact with the data rendered within a viewer.

        Notes
        -----
        If viewer does not have a reference, it is going to try to look
        up the viewer using the given reference as ID.

        Parameters
        ----------
        viewer_reference : str
            The reference to the viewer defined with the ``reference`` key
            in the YAML configuration file.

        Returns
        -------
        viewer : `~glue_jupyter.bqplot.common.BqplotBaseView`
            The viewer class instance.
        """
        return self._viewer_by_reference(viewer_reference, fallback_to_id=True)

    def get_viewer_by_id(self, vid):
        """Like :meth:`get_viewer` but use ID directly instead of reference name.
        This is useful when reference name is `None`.
        """
        return self._viewer_store.get(vid)

    def _override_viewer_tools(self, callable, name):
        """
        Override the default set of tools available in a viewer.

        Parameters
        ----------
        callable : function
            A function that takes a viewer instance as its only argument and
            returns a list of tool instances to be used in the viewer.
            If `None` is returned, the default tools will be used (first three sections
            of the original tools, containing zoom/pan tools only).
        name : str
            The label to show in the viewer toolbar for the custom tool set.
        """
        for viewer in list(self._viewer_store.values()):
            tools_nested, selected_tool = callable(viewer)
            if tools_nested is None:
                tools_nested = viewer.toolbar._original_tools_nested[:3]
            viewer.toolbar.override_tools(tools_nested, name)
            if selected_tool is not None:
                viewer.toolbar.active_tool_id = selected_tool

    def _get_wcs_from_subset(self, subset_state, data=None):
        """ Usually WCS is subset.parent.coords, except special cubeviz case."""
        if data is None:
            parent_data = self.data_collection[subset_state.attributes[0].parent.label]
        else:
            parent_data = self.data_collection[data]

        # If 3D spectral coords, extract celestial WCS
        if (getattr(parent_data.coords, 'world_n_dim', None) == 3
                and get_spatial_wcs(parent_data.coords)):
            return get_spatial_wcs(parent_data.coords)
        # If 2D coords, return as is
        elif getattr(parent_data.coords, 'world_n_dim', None) == 2:
            return parent_data.coords
        # If _orig_spatial_wcs is stored, use that (cubeviz case)
        elif parent_data.meta.get("_orig_spatial_wcs"):
            return parent_data.meta.get("_orig_spatial_wcs")
        else:
            return None

    def get_subsets(self, subset_name=None, spectral_only=False,
                    spatial_only=False, object_only=False,
                    simplify_spectral=True, use_display_units=True,
                    include_sky_region=False, wrt_data=None):
        """
        Returns all branches of glue subset tree in the form that subset plugin
        can recognize.

        Parameters
        ----------
        subset_name : str
            The subset name.
        spectral_only : bool
            Return only spectral subsets.
        spatial_only : bool
            Return only spatial subsets, except masked subsets (uncommon).
        object_only : bool
            Return only object relevant information and
            leave out the region class name and glue_state.
        simplify_spectral : bool
            Return a composite spectral subset collapsed to a simplified
            SpectralRegion.
        use_display_units : bool, optional
            Whether to convert to the display units defined in the
            :ref:`Unit Conversion <unit-conversion>` plugin.
        include_sky_region : bool
            If True, for spatial subsets that have a WCS associated with their
            parent data, return a sky region in addition to pixel region. If
            subset is composite, a sky region for each constituent subset will
            be returned.
        wrt_data : str or None
            Name of data to use for applying WCS to subset when returning as
            a sky region object.

        Returns
        -------
        data : dict
            Returns a nested dictionary with, for each subset, 'name', 'glue_state',
            'region', 'sky_region' (set to None if not applicable), and 'subset_state'.
            If subset is composite, each constituant subset will be included individually.
        """

        dc = self.data_collection
        subsets = dc.subset_groups

        all_subsets = {}

        # If we only want one subset, no need to loop through them all
        if subset_name not in (None, ""):
            if isinstance(subset_name, str):
                subsets = [subset for subset in subsets if subset.label == subset_name]
                if subsets == []:
                    all_labels = sorted(sg.label for sg in dc.subset_groups)
                    raise ValueError(f"{subset_name} not in {all_labels}")
            else:
                raise ValueError("subset_name must be a string.")

        for subset in subsets:

            label = subset.label

            if isinstance(subset.subset_state, CompositeSubsetState):
                # Region composed of multiple ROI or Range subset
                # objects that must be traversed
                subset_region = self.get_sub_regions(subset.subset_state,
                                                     simplify_spectral, use_display_units,
                                                     get_sky_regions=include_sky_region,
                                                     wrt_data=wrt_data)

            elif isinstance(subset.subset_state, RoiSubsetState):
                if (hasattr(subset.subset_state.roi, 'width')
                        and (subset.subset_state.roi.width() <= 0
                             or subset.subset_state.roi.height() <= 0)):
                    subset_region = None
                else:
                    subset_region = self._get_roi_subset_definition(subset.subset_state,
                                                                    to_sky=include_sky_region,
                                                                    wrt_data=wrt_data)

            elif isinstance(subset.subset_state, RangeSubsetState):
                # 2D regions represented as SpectralRegion objects
                subset_region = self._get_range_subset_bounds(subset.subset_state,
                                                              simplify_spectral,
                                                              use_display_units)

            elif isinstance(subset.subset_state, MultiMaskSubsetState):
                subset_region = self._get_multi_mask_subset_definition(subset.subset_state)

            else:
                # subset.subset_state can be an instance of something else
                # we do not know how to handle yet
                all_subsets[label] = [{"name": subset.subset_state.__class__.__name__,
                                       "glue_state": subset.subset_state.__class__.__name__,
                                       "region": None,
                                       "sky_region": None,
                                       "subset_state": subset.subset_state}]
                continue

            # Is the subset spectral, spatial, temporal?
            is_spectral = self._is_subset_spectral(subset_region)
            is_temporal = self._is_subset_temporal(subset_region)

            # Remove duplicate spectral regions
            if is_spectral and isinstance(subset_region, SpectralRegion):
                subset_region = self._remove_duplicate_bounds(subset_region)

            if spectral_only and is_spectral:
                if object_only and not simplify_spectral:
                    all_subsets[label] = [reg['region'] for reg in subset_region]
                else:
                    all_subsets[label] = subset_region
            elif spatial_only and not is_spectral:
                if object_only:
                    all_subsets[label] = [reg['region'] for reg in subset_region]
                else:
                    all_subsets[label] = subset_region
            elif not spectral_only and not spatial_only:
                # General else statement if no type was specified
                if object_only and not isinstance(subset_region, SpectralRegion):
                    all_subsets[label] = [reg['region'] for reg in subset_region]
                else:
                    all_subsets[label] = subset_region

            if not (spectral_only or spatial_only) and is_temporal:
                if object_only:
                    all_subsets[label] = [reg['region'] for reg in subset_region]
                else:
                    all_subsets[label] = subset_region

        if subset_name:
            return all_subsets[subset_name]
        else:
            return all_subsets

    def _is_subset_spectral(self, subset_region):
        if isinstance(subset_region, SpectralRegion):
            return True
        elif isinstance(subset_region, list) and len(subset_region) > 0:
            if isinstance(subset_region[0]['region'], SpectralRegion):
                return True
        return False

    def _is_subset_temporal(self, subset_region):
        if isinstance(subset_region, Time):
            return True
        elif isinstance(subset_region, list):
            if isinstance(subset_region[0]['region'], Time):
                return True
        return False

    def _remove_duplicate_bounds(self, spec_regions):
        regions_no_dups = None

        for region in spec_regions:
            if not regions_no_dups:
                regions_no_dups = region
            elif region.bounds not in regions_no_dups.subregions:
                regions_no_dups += region
        return regions_no_dups

    def _get_range_subset_bounds(self, subset_state,
                                 simplify_spectral=True, use_display_units=False):
        # TODO: Use global display units
        # units = dc[0].data.coords.spectral_axis.unit
        if not hasattr(subset_state.att, "parent"):  # e.g., Cubeviz
            viewer = self.get_viewer(self._jdaviz_helper._default_spectrum_viewer_reference_name)
            data = viewer.data()
            if data and len(data) > 0 and isinstance(data[0], Spectrum):
                units = data[0].spectral_axis.unit
            else:
                raise ValueError("Unable to find spectral axis units")
        else:
            data = subset_state.att.parent
            if "Catalog" in data.meta.get('_importer', ''):
                # TODO: Handle catalog data with units of the x and y axes of the scatter plot
                units = u.Unit('')
            else:
                ndim = data.get_component("flux").ndim
                if ndim == 2:
                    units = u.pix
                else:
                    handler, _ = data_translator.get_handler_for(Spectrum)
                    spec = handler.to_object(data)
                    units = spec.spectral_axis.unit

        if "Catalog" in data.meta.get('_importer', ''):
            # We use a wrapper around SpectralRegion with a more appropriate name
            spec_region = RangeRegion(subset_state.lo * units, subset_state.hi * units)
        elif use_display_units and units not in (u.pix,):
            # converting may result in flipping order (wavelength <-> frequency)
            ret_units = self._get_display_unit('spectral')
            subset_bounds = [(subset_state.lo * units).to(ret_units, u.spectral()),
                             (subset_state.hi * units).to(ret_units, u.spectral())]
            spec_region = SpectralRegion(min(subset_bounds), max(subset_bounds))
        else:
            spec_region = SpectralRegion(subset_state.lo * units, subset_state.hi * units)

        if not simplify_spectral:
            return [{"name": subset_state.__class__.__name__,
                     "glue_state": subset_state.__class__.__name__,
                     "region": spec_region,
                     "sky_region": None,  # not implemented for spectral, include for consistancy
                     "subset_state": subset_state}]
        return spec_region

    def _get_multi_mask_subset_definition(self, subset_state):

        return [{"name": subset_state.__class__.__name__,
                 "glue_state": subset_state.__class__.__name__,
                 "region": subset_state.total_masked_first_data(),
                 "sky_region": None,
                 "subset_state": subset_state}]

    def _get_roi_subset_definition(self, subset_state, to_sky=False, wrt_data=None):
        wcs = None
        # If SkyRegion is explicitly requested or the user has specified something for
        # wrt_data, this will be true
        if to_sky or wrt_data is not None:
            wcs = self._get_wcs_from_subset(subset_state, data=wrt_data)

        # if no spatial wcs on subset, we have to skip computing sky region for this subset
        # but want to do so without raising an error (since many subsets could be requested)
        roi_as_sky_region = None
        if wcs is not None:
            parent_coords = subset_state.attributes[0].parent.coords
            if (self.config == 'cubeviz'
                    or getattr(parent_coords, 'world_n_dim', None) == 3):
                try:
                    parent_wcs = get_spatial_wcs(parent_coords) or wcs
                except Exception:  # pragma: no cover
                    parent_wcs = wcs
                roi_as_sky_region = roi_subset_state_to_region(subset_state).to_sky(parent_wcs)
            else:
                roi_as_sky_region = roi_subset_state_to_region(subset_state, to_sky=True)

            roi_as_region = roi_as_sky_region.to_pixel(wcs)
        else:
            # pixel region
            roi_as_region = roi_subset_state_to_region(subset_state)

        return [{"name": subset_state.roi.__class__.__name__,
                 "glue_state": subset_state.__class__.__name__,
                 "region": roi_as_region,
                 "sky_region": roi_as_sky_region,
                 "subset_state": subset_state}]

    def get_sub_regions(self, subset_state, simplify_spectral=True,
                        use_display_units=False, get_sky_regions=False,
                        wrt_data=None):

        if isinstance(subset_state, CompositeSubsetState):
            if subset_state and hasattr(subset_state, "state2") and subset_state.state2:
                one = self.get_sub_regions(subset_state.state1,
                                           simplify_spectral, use_display_units,
                                           get_sky_regions=get_sky_regions,
                                           wrt_data=wrt_data)
                two = self.get_sub_regions(subset_state.state2,
                                           simplify_spectral, use_display_units,
                                           get_sky_regions=get_sky_regions,
                                           wrt_data=wrt_data)
                if simplify_spectral and isinstance(two, SpectralRegion):
                    merge_func = self._merge_overlapping_spectral_regions_worker
                else:
                    def merge_func(spectral_region):  # noop
                        return spectral_region

                if isinstance(one, list) and "glue_state" in one[0]:
                    one[0]["glue_state"] = subset_state.__class__.__name__

                if (isinstance(one, list)
                        and isinstance(one[0]["subset_state"], MultiMaskSubsetState)
                        and simplify_spectral):
                    return two
                elif (isinstance(two, list)
                        and isinstance(two[0]["subset_state"], MultiMaskSubsetState)
                        and simplify_spectral):
                    return one

                if isinstance(subset_state.state2, InvertState):
                    # This covers the REMOVE subset mode

                    # As an example for how this works:
                    # a = SpectralRegion(4 * u.um, 7 * u.um) + SpectralRegion(9 * u.um, 11 * u.um)
                    # b = SpectralRegion(5 * u.um, 6 * u.um)
                    # After running the following code with a as one and b as two:
                    # Spectral Region, 3 sub-regions:
                    #   (4.0 um, 5.0 um)    (6.0 um, 7.0 um)    (9.0 um, 11.0 um)
                    if isinstance(two, SpectralRegion):
                        new_spec = None
                        for sub in one:
                            if not new_spec:
                                new_spec = two.invert(sub.lower, sub.upper)
                            else:
                                new_spec += two.invert(sub.lower, sub.upper)
                        return new_spec
                    else:
                        if isinstance(two, list):
                            two[0]['glue_state'] = "AndNotState"
                        return merge_func(one + two)
                elif subset_state.op is operator.and_:
                    # This covers the AND subset mode

                    # Example of how this works with "one" being the AND region
                    # and "two" being two Range subsets connected by an OR state:
                    # one = SpectralRegion(4.5 * u.um, 7.5 * u.um)
                    # two = SpectralRegion(4 * u.um, 5 * u.um) + SpectralRegion(7 * u.um, 8 * u.um)
                    #
                    # oppo = two.invert(one.lower, one.upper)
                    # Spectral Region, 1 sub-regions:
                    #   (5.0 um, 7.0 um)
                    #
                    # oppo.invert(one.lower, one.upper)
                    # Spectral Region, 2 sub-regions:
                    #   (4.5 um, 5.0 um)   (7.0 um, 7.5 um)
                    if isinstance(two, SpectralRegion):
                        # Taking an AND state of an empty region is allowed
                        # but there is no way for SpectralRegion to display that information.
                        # Instead, we raise a ValueError
                        if one.upper.value < two.lower.value or one.lower.value > two.upper.value:
                            raise ValueError("AND mode should overlap with existing subset")
                        oppo = two.invert(one.lower, one.upper)

                        return oppo.invert(one.lower, one.upper)
                    else:
                        return merge_func(two + one)
                elif subset_state.op is operator.or_:
                    # This covers the ADD subset mode
                    # one + two works for both Range and ROI subsets
                    if one and two:
                        return merge_func(two + one)
                    elif one:
                        return one
                    elif two:
                        return two
                elif subset_state.op is operator.xor:
                    # This covers the XOR subset mode

                    # Example of how this works, with "one" acting
                    # as the XOR region and "two" as two ranges joined
                    # by an OR:
                    # a = SpectralRegion(4 * u.um, 5 * u.um)
                    # b = SpectralRegion(6 * u.um, 9 * u.um)
                    #
                    # one = SpectralRegion(4.5 * u.um, 12 * u.um)
                    # two = a + b

                    # two.invert(one.lower, one.upper)
                    # Spectral Region, 2 sub-regions:
                    #   (5.0 um, 6.0 um)    (9.0 um, 12.0 um)

                    # one.invert(two.lower, two.upper)
                    # Spectral Region, 1 sub-regions:
                    #   (4.0 um, 4.5 um)

                    # two.invert(one.lower, one.upper) + one.invert(two.lower, two.upper)
                    # Spectral Region, 3 sub-regions:
                    #   (4.0 um, 4.5 um)    (5.0 um, 6.0 um)    (9.0 um, 12.0 um)

                    if isinstance(two, SpectralRegion):
                        # This is the main application of XOR to other regions
                        if one.lower > two.lower and one.upper < two.upper:
                            if len(two) < 2:
                                inverted_region = one.invert(two.lower, two.upper)
                            else:
                                two_2 = None
                                for subregion in two:
                                    temp_region = None
                                    # No overlap
                                    if subregion.lower > one.upper or subregion.upper < one.lower:
                                        continue
                                    temp_lo = max(subregion.lower, one.lower)
                                    temp_hi = min(subregion.upper, one.upper)
                                    temp_region = SpectralRegion(temp_lo, temp_hi)
                                    if two_2:
                                        two_2 += temp_region
                                    else:
                                        two_2 = temp_region
                                inverted_region = two_2.invert(one.lower, one.upper)
                        else:
                            inverted_region = two.invert(one.lower, one.upper)

                        new_region = None
                        for subregion in two:
                            temp_region = None
                            # Add all subregions that do not intersect with XOR region
                            # to a new SpectralRegion object
                            if subregion.lower > one.upper or subregion.upper < one.lower:
                                temp_region = subregion
                            # Partial overlap
                            elif subregion.lower < one.lower and subregion.upper < one.upper:
                                temp_region = SpectralRegion(subregion.lower, one.lower)
                            elif subregion.upper > one.upper and subregion.lower > one.lower:
                                temp_region = SpectralRegion(one.upper, subregion.upper)

                            if not temp_region:
                                continue

                            if new_region:
                                new_region += temp_region
                            else:
                                new_region = temp_region

                        # This adds the edge regions that are otherwise not included
                        if new_region:
                            return merge_func(new_region + inverted_region)
                        return inverted_region
                    else:
                        return merge_func(two + one)
            else:
                # This gets triggered in the InvertState case where state1
                # is an object and state2 is None
                return self.get_sub_regions(subset_state.state1,
                                            simplify_spectral,
                                            use_display_units,
                                            get_sky_regions=get_sky_regions,
                                            wrt_data=wrt_data)
        elif subset_state is not None:
            # This is the leaf node of the glue subset state tree where
            # a subset_state is either ROI, Range, or MultiMask.
            if isinstance(subset_state, RoiSubsetState):
                return self._get_roi_subset_definition(subset_state, to_sky=get_sky_regions,
                                                       wrt_data=wrt_data)

            elif isinstance(subset_state, RangeSubsetState):
                return self._get_range_subset_bounds(subset_state,
                                                     simplify_spectral, use_display_units)
            elif isinstance(subset_state, MultiMaskSubsetState):
                return self._get_multi_mask_subset_definition(subset_state)

    def delete_subsets(self, subset_labels=None):
        """
        Delete all or specified subsets in app.

        This method removes subsets based on the provided ``subset_labels`` (a
        single subset label or multiple labels). If ``subset_labels``
        is None (default), all subsets will be removed.

        Parameters
        ----------
        subset_labels : str or list of str or None
            The label(s) of the subsets to delete. If None, all subsets will be
            removed.
        """

        # delete all subsets
        if subset_labels is None:
            for subset_group in self.data_collection.subset_groups:
                self.data_collection.remove_subset_group(subset_group)

        else:
            if isinstance(subset_labels, str):
                subset_labels = [subset_labels]
            labels = np.asarray(subset_labels)
            sg = self.data_collection.subset_groups
            subset_grp_labels = {s.label: s for s in sg}

            # raise ValueError if any subset in 'subset_labels' isn't actually
            # in the data collection, before deleting subsets
            invalid_labels = ~np.isin(labels, list(subset_grp_labels.keys()))
            if np.any(invalid_labels):
                bad = ', '.join([x for x in labels[invalid_labels]])
                raise ValueError(f'{bad} not in data collection, can not delete.')
            else:
                for label in labels:
                    self.data_collection.remove_subset_group(subset_grp_labels[label])

    def _get_display_unit(self, axis):
        if self._jdaviz_helper is None:
            # cannot access either the plugin or the spectrum viewer.
            # Plugins that access the unit at this point will need to
            # detect that they are set to unitless and attempt again later.
            return ''

        try:
            uc = self.get_tray_item_from_name('g-unit-conversion')  # even if not relevant
        except KeyError:
            # UC plugin not available (should only be for: imviz, mosviz)
            uc = None
        if uc is None:  # noqa
            # fallback on native units (unit conversion is not enabled)
            if hasattr(self._jdaviz_helper, '_default_spectrum_viewer_reference_name'):
                viewer_name = self._jdaviz_helper._default_spectrum_viewer_reference_name
            elif hasattr(self._jdaviz_helper, '_default_spectrum_2d_viewer_reference_name'):
                viewer_name = self._jdaviz_helper._default_spectrum_2d_viewer_reference_name
            elif axis == 'temporal':
                # No unit for ramp's time (group/resultant) axis:
                return None
            else:
                raise NotImplementedError("No default viewer reference found.")
            if axis == 'spectral':
                sv = self.get_viewer(viewer_name)
                return sv.data()[0].spectral_axis.unit
            elif axis in ('flux', 'sb', 'spectral_y'):
                sv = self.get_viewer(viewer_name)
                sv_y_unit = sv.data()[0].flux.unit
                if axis == 'spectral_y':
                    return sv_y_unit
                # since this is where we're falling back on native units (UC plugin might not exist)
                # first check the spectrum viewer y axis for any solid angle unit (i think that it
                # will ALWAYS be in flux, but just to be sure). If no solid angle unit is found,
                # check the flux viewer for surface brightness units
                sv_y_angle_unit = is_unit_per_solid_angle(sv_y_unit, return_unit=True)

                # check flux viewer if none in spectral viewer
                fv_angle_unit = None
                if not sv_y_angle_unit:
                    if hasattr(self._jdaviz_helper, '_default_flux_viewer_reference_name'):
                        vname = self._jdaviz_helper._default_flux_viewer_reference_name
                        fv = self.get_viewer(vname)
                        fv_unit = fv.data()[0].get_object().flux.unit
                        fv_angle_unit = is_unit_per_solid_angle(
                            fv_unit, return_unit=True)
                    else:
                        # mosviz, not sure what to do here but can't access flux
                        # viewer the same way. once we force the UC plugin to
                        # exist this won't matter anyway because units can be
                        # acessed from the plugin directly. assume u.sr for now
                        fv_angle_unit = u.sr

                solid_angle_unit = sv_y_angle_unit or fv_angle_unit

                if axis == 'flux':
                    if sv_y_angle_unit:
                        return sv_y_unit * solid_angle_unit
                    return sv_y_unit
                elif axis == 'sb':
                    if sv_y_angle_unit:
                        return sv_y_unit
                    return sv_y_unit / solid_angle_unit
            else:
                raise ValueError(f"could not find units for axis='{axis}'")
        if axis == 'spectral_y':
            return uc.spectral_y_unit
        try:
            return getattr(uc, f'{axis}_unit_selected')
        except AttributeError:
            raise ValueError(f"could not find display unit for axis='{axis}'")

    def simplify_spectral_subset(self, subset_name, att, overwrite=False):
        """
        Convert a composite spectral subset consisting of And, AndNot, Or, Replace, and Xor
        into one consisting of just Range and Or state objects.

        Parameters
        ----------
        subset_name : str
            Name of subset to simplify.
        att : str
            Attribute that the subset uses to apply to data.
        overwrite : bool
            Whether to update the current subset with the simplified state or apply it
            to a new subset.
        """
        if self.is_there_overlap_spectral_subset(subset_name):
            new_state = self.merge_overlapping_spectral_regions(subset_name, att)
        else:
            new_state = None
            spectral_region = self.get_subsets(subset_name, spectral_only=True)
            # Reverse through sub regions so that they are added back
            # in the order of lowest values to highest
            for index in range(len(spectral_region) - 1, -1, -1):
                convert_to_range = RangeSubsetState(spectral_region[index].lower.value,
                                                    spectral_region[index].upper.value,
                                                    att)
                if new_state is None:
                    new_state = convert_to_range
                else:
                    new_state = new_state | convert_to_range

        dc = self.data_collection
        if not overwrite:
            dc.new_subset_group(subset_state=new_state)
        else:
            old_subset = [subsets for subsets in dc.subset_groups
                          if subsets.label == subset_name][0]
            old_subset.subset_state = new_state

    def is_there_overlap_spectral_subset(self, subset_name):
        """
        Returns True if the spectral subset with subset_name has overlapping
        subregions.
        """
        spectral_region = self.get_subsets(subset_name, simplify_spectral=False, spectral_only=True)
        n_reg = len(spectral_region)
        if not spectral_region or n_reg < 2:
            return False
        for index in range(n_reg - 1):
            if spectral_region[index]['region'].upper.value >= spectral_region[index + 1]['region'].lower.value:  # noqa: E501
                return True
        return False

    @staticmethod
    def _merge_overlapping_spectral_regions_worker(spectral_region):
        if len(spectral_region) < 2:  # noop
            return spectral_region

        merged_regions = spectral_region[0]  # Instantiate merged regions
        for cur_reg in spectral_region[1:]:
            # If the lower value of the current subregion is less than or equal to the upper
            # value of the last subregion added to merged_regions, update last region in
            # merged_regions with the max upper value between the two regions.
            if cur_reg.lower <= merged_regions.upper:
                merged_regions._subregions[-1] = (
                    merged_regions._subregions[-1][0],
                    max(cur_reg.upper, merged_regions._subregions[-1][1]))
            else:
                merged_regions += cur_reg
        return merged_regions

    def merge_overlapping_spectral_regions(self, subset_name, att):
        """
        Takes a spectral subset with subset_name and returns an ``OrState`` object
        that merges all overlapping subregions.

        Parameters
        ----------
        subset_name : str
            Name of subset to simplify.
        att : str
            Attribute that the subset uses to apply to data.
        """
        merged_regions = self.get_subsets(subset_name, spectral_only=True)

        new_state = None
        for region in reversed(merged_regions):
            convert_to_range = RangeSubsetState(region.lower.value, region.upper.value, att)
            if new_state:
                new_state = new_state | convert_to_range
            else:
                new_state = convert_to_range

        return new_state

    @staticmethod
    def _is_pixel_component(comp):
        """
        Determine if a component represents pixel coordinates.

        Parameters
        ----------
        comp : `~glue.core.component.Component`
            The component to check.

        Returns
        -------
        bool
            True if the component represents pixel coordinates, False otherwise.

        Notes
        -----
        Returns True if ``_component_type`` contains 'pixel'
        (e.g., 'pixel', 'x:pixel', 'spectral_axis:pixel').
        All data loaded through the importer infrastructure has ``_component_type``
        explicitly set for pixel-axis components, so no label-based fallback is needed.
        """
        comp_type = getattr(comp, '_component_type', None)
        return bool(comp_type and 'pixel' in comp_type)

    def add_data(self, data, data_label=None, notify_done=True, parent=None):
        """
        Add data to the Glue ``DataCollection``.

        Parameters
        ----------
        data : any
            Data to be stored in the ``DataCollection``. This must either be
            a `~glue.core.data.Data` instance, or an arbitrary data instance
            for which there exists data translation functions in the
            glue astronomy repository.
        data_label : str, optional
            The name associated with this data. If none is given, label is pulled
            from the input data (if `~glue.core.data.Data`) or a generic name is
            generated.
        notify_done : bool
            Flag controlling whether a snackbar message is set when the data is
            added to the app. Set to False to avoid overwhelming the user if
            lots of data is getting loaded at once.
        parent : str, optional
            Associate the added Data entry as the child of layer ``parent``.
        """

        if not data_label and hasattr(data, "label"):
            data_label = data.label
        if data_label is None:
            data_label = "Unknown"

        self.data_collection[data_label] = data

        # Set _component_type for all components if not already set.
        # This ensures consistent component typing for data added directly via add_data()
        # as well as data from importers (which may override with more specific types).
        def _physical_type_from_component(comp_id, comp):
            try:
                comp_units = comp.units
                if comp_units is None or comp_units == '':
                    return comp_units, None
                return comp_units, str(u.Unit(comp_units).physical_type)
            except (ValueError, TypeError, AttributeError):
                return comp_units, None

        dc_entry = self.data_collection[data_label]
        for comp_id in dc_entry.components:
            # Only set _component_type if not already set (e.g., by an importer)
            if not hasattr(comp_id, '_component_type') or comp_id._component_type is None:
                comp_units, physical_type = _physical_type_from_component(
                    str(comp_id), dc_entry.get_component(comp_id))

                # Detect pixel components by label (they have no physical units)
                # This ensures _component_type is set even when physical_type is None
                if 'Pixel Axis' in str(comp_id):
                    comp_id._component_type = 'pixel'
                else:
                    # Use physical_type as default (same as BaseImporter.assign_component_type)
                    comp_id._component_type = physical_type

        # manage associated Data entries:
        self._add_assoc_data_as_parent(data_label)
        if parent is not None:
            data_collection_labels = [data.label for data in self.data_collection]
            if parent not in data_collection_labels:
                raise ValueError(f'parent "{parent}" is not a valid data label in '
                                 f'the data collection: {data_collection_labels}.')

            # Does the parent Data have a parent? If so, raise error:
            parent_of_parent = self._get_assoc_data_parent(parent)
            if parent_of_parent is not None:
                raise NotImplementedError('Data associations are currently supported '
                                          'between root layers (without parents) and their '
                                          f'children, but the proposed parent "{parent}" has '
                                          f'parent "{parent_of_parent}".')
            self._set_assoc_data_as_child(data_label, new_parent_label=parent)

        # Send out a toast message
        if notify_done:
            snackbar_message = SnackbarMessage(
                f"Data '{data_label}' successfully added.", sender=self, color="success")
            self.hub.broadcast(snackbar_message)

    def _update_layer_icons(self, old_label, new_label):
        """
        Update layer icons dictionary when renaming an item.

        Parameters
        ----------
        old_label : str
            The old label of the item.
        new_label : str
            The new label of the item.
        """
        if old_label in self.state.layer_icons:
            self.state.layer_icons[new_label] = self.state.layer_icons[old_label]
            _ = self.state.layer_icons.pop(old_label)

        # Update _data_associations to maintain parent-child relationships
        if old_label in self._data_associations:
            # Move the association entry to the new label
            self._data_associations[new_label] = self._data_associations.pop(old_label)

            # Update parent references in children
            children = self._data_associations[new_label].get('children', [])
            for child_label in children:
                if child_label in self._data_associations:
                    self._data_associations[child_label]['parent'] = new_label

        # Check if this is a child being renamed - update parent's children list
        for data_label, assoc_data in self._data_associations.items():
            if old_label in assoc_data.get('children', []):
                # Replace old label with new label in children list
                children = assoc_data['children']
                children[children.index(old_label)] = new_label
                break

    def _update_data_items_list(self, old_label, new_label):
        """
        Update state.data_items list when renaming an item.

        Parameters
        ----------
        old_label : str
            The old label of the item.
        new_label : str
            The new label of the item.
        """
        for data_item in self.state.data_items:
            if data_item['name'] == old_label:
                data_item['name'] = new_label
                break

    def _update_live_plugin_results_metadata(self, data, old_label, new_label, subscription_type):
        """
        Update live plugin results metadata when renaming an item.

        Parameters
        ----------
        data : glue.core.Data
            The data object containing metadata to update.
        old_label : str
            The old label of the item.
        new_label : str
            The new label of the item.
        subscription_type : str
            The type of subscription to update ('data' or 'subset').

        Returns
        -------
        modified : bool
            True if metadata was modified, False otherwise.
        """
        if not (hasattr(data, 'meta') and '_update_live_plugin_results' in data.meta):
            return False

        results_dict = data.meta['_update_live_plugin_results']

        # Get list of attribute names that reference the item
        attrs = results_dict.get('_subscriptions', {}).get(subscription_type, [])

        # Update any reference attributes that match old_label
        modified = False
        for attr_name in attrs:
            if results_dict.get(attr_name) == old_label:
                results_dict[attr_name] = new_label
                modified = True

        # Update add_results label if it exists and matches
        # This ensures that auto-update tracking continues after data renaming
        if 'add_results' in results_dict and isinstance(results_dict['add_results'], dict):
            if results_dict['add_results'].get('label') == old_label:
                results_dict['add_results']['label'] = new_label
                modified = True

        # Note: We modify the dict in place, which is sufficient for the metadata
        # to be updated. No need to reassign to data.meta

        return modified

    def check_rename_availability(self, old_label, new_label, is_subset=False):
        """
        Check if new label already exists in reserved labels.
        Used by front-end for dynamic user warning.
        """
        # Always check that the new label doesn't already exist in reserved labels
        # (unless we're just keeping the same name)
        if new_label is None:
            return

        if new_label != old_label and new_label.strip() in self._reserved_labels:
            msg = (f'Cannot rename to {new_label}: '
                   'name already exists in data collection or subsets or is unavailable.')
            raise ValueError(msg)

        # When renaming a subset, also perform subset-specific validation
        if is_subset:
            self._check_valid_subset_label(new_label)

    def rename_data(self, old_label, new_label):
        """
        Rename data in the data collection and update all references.

        Parameters
        ----------
        old_label : str
            The current label of the data to rename.
        new_label : str
            The new label for the data.
        """
        self.check_rename_availability(old_label, new_label)
        data = self.data_collection[old_label]

        # Set flag to indicate rename is in progress
        # This allows handlers to skip processing during renames
        self._renaming_data = True
        # Rename the data object
        # Note: _rename_single_data will reset _renaming_data at the end
        # to ensure callbacks have access to the flag during processing
        self._rename_single_data(old_label, new_label, data)

    def _rename_single_data(self, old_label, new_label, data):
        """
        Rename a single data entry. This is a helper method used by rename_data.

        Parameters
        ----------
        old_label : str
            The current label of the data to rename.
        new_label : str
            The new label for the data.
        data : glue.core.Data
            The data object to rename.
        """
        try:
            # Update the data label in the data object itself
            data.label = new_label

            # Update state.data_items
            self._update_data_items_list(old_label, new_label)

            # Update live plugin results if metadata exists
            self._update_live_plugin_results_metadata(data, old_label, new_label, 'data')

            # Update metadata in OTHER data that subscribe to the renamed data
            for d in self.data_collection:
                if d is data:
                    continue
                self._update_live_plugin_results_metadata(d, old_label, new_label, 'data')

            # Clear cached references to old label
            self._clear_object_cache(old_label)

            # Update reserved labels
            if old_label in self._reserved_labels:
                self._reserved_labels.remove(old_label)
            self._reserved_labels.add(new_label)

            # Broadcast the message BEFORE updating layer_icons
            # This is critical: layer_icons has callbacks that trigger
            # _update_items() in DatasetSelect/LayerSelect. If we
            # broadcast DataRenamedMessage first, the handlers can
            # update their 'selected' trait values before _update_items()
            # runs. This prevents _apply_default_selection from changing
            # 'selected' and triggering observers that would cause
            # plugins to re-process data (like auto-extraction).
            self.hub.broadcast(DataRenamedMessage(data, old_label, new_label, sender=self))

            # Now update layer icons - callbacks will fire but selected
            # values are already updated
            self._update_layer_icons(old_label, new_label)

            # Update viewer layer states and reference data
            for viewer_id, viewer in list(self._viewer_store.items()):
                # Update reference data if it matches old label
                if (hasattr(viewer.state, 'reference_data')
                        and viewer.state.reference_data is not None
                        and viewer.state.reference_data.label == old_label):
                    viewer.state.reference_data = data

            # Updated derived data if applicable
            self._rename_derived_data(old_label, new_label, 'data')

        finally:
            # Reset the renaming flag after all callbacks have been processed
            # This ensures that _apply_default_selection in plugin components
            # will skip resetting the selected value during the rename process
            self._renaming_data = False

    def _rename_derived_data(self, old_label, new_label, data_type):
        for d in self.data_collection:
            data_renamed = False
            if data_type == 'subset':
                # Extracted spectra are named, e.g., 'Data (Subset 1, sum)'
                label_base = d.label.split('(')[-1].split(',')[0]
            else:
                label_base = d.label.split('(')[0].split('[')[0].strip()
            # Extracted spectra are named, e.g., 'Data (Subset 1, sum)'
            if label_base == old_label:
                old_data_label = d.label
                new_data_label = d.label.replace(old_label, new_label)
                d.label = new_data_label
                self._update_layer_icons(old_data_label, new_data_label)

                # Update the entries in the old data menu
                self._update_data_items_list(old_data_label, new_data_label)
                data_renamed = True

            # Update live plugin results subscriptions
            modified = self._update_live_plugin_results_metadata(d, old_label, new_label,
                                                                 data_type)

            # If derived data was renamed, update the label in add_results
            if data_renamed and modified:
                if hasattr(d, 'meta') and '_update_live_plugin_results' in d.meta:
                    results_dict = d.meta['_update_live_plugin_results']
                    if 'add_results' in results_dict:
                        results_dict['add_results']['label'] = new_data_label
                        d.meta['_update_live_plugin_results'] = results_dict

    def return_data_label(self, loaded_object, ext=None, alt_name=None, check_unique=True):
        """
        Returns a unique data label that can be safely used to load data into data collection.

        Parameters
        ----------
        loaded_object : str or object
            The path to a data file or FITS HDUList or image object or Spectrum or
            NDData array or numpy.ndarray.
        ext : str, optional
            The extension (or other distinguishing feature) of data used to identify it.
            For example, "filename[FLUX]" where "FLUX" is the ext value.
        alt_name : str, optional
            Alternate names that can be used if none of the options provided are valid.
        check_unique : bool
            Included so that this method can be used with data label retrieval in addition
            to generation.

        Returns
        -------
        data_label : str
            A unique data label that at its root is either given by the user at load time
            or created by Jdaviz using a description of the loaded filetype.
        """
        data_label = None

        if loaded_object is None:
            pass
        elif isinstance(loaded_object, str):
            # This is either the full file path or the basename or the user input data label
            if loaded_object.lower().endswith(('.jpg', '.jpeg', '.png')):
                file_format = loaded_object.lower().split(".")[-1]
                loaded_object = os.path.splitext(os.path.basename(loaded_object))[0]
                data_label = f"{loaded_object}[{file_format}]"
            elif os.path.isfile(loaded_object) or os.path.isdir(loaded_object):
                # File that is not an image file
                data_label = os.path.splitext(os.path.basename(loaded_object))[0]
            else:
                # Not a file path so assumed to be a data label
                data_label = loaded_object
        elif isinstance(loaded_object, fits.hdu.hdulist.HDUList):
            if hasattr(loaded_object, 'file_name'):
                data_label = f"{loaded_object.file_name}[HDU object]"
            else:
                data_label = "Unknown HDU object"
        elif isinstance(loaded_object, Spectrum):
            data_label = "Spectrum"
        elif isinstance(loaded_object, NDData):
            data_label = "NDData"
        elif isinstance(loaded_object, np.ndarray):
            data_label = "Array"

        if data_label is None and alt_name is not None and isinstance(alt_name, str):
            data_label = alt_name
        elif data_label is None:
            data_label = "Unknown"

        if check_unique:
            data_label = self.return_unique_name(data_label, ext=ext)

        return data_label

    def return_unique_name(self, label, typ='data', ext=None):
        if typ == 'data':
            exist_labels = self.data_collection.labels
        elif typ == 'viewer':
            exist_labels = list(self._viewer_store.keys())
        elif isinstance(typ, list):
            exist_labels = typ
        else:
            raise ValueError("typ must be either 'data', 'viewer', or a list of strings")
        if label is None:
            label = "Unknown"

        # This regex checks for any length of characters that end
        # with a space followed by parenthesis with a number inside.
        # If there is a match, the space and parenthesis section will be
        # removed so that the remainder of the label can be checked
        # against the label.
        check_if_dup = re.compile(r"(.*)(\s\(\d*\))$")

        # Helper function to extract base label (without dup suffix)
        def get_base_label(lbl):
            m = check_if_dup.match(lbl)
            return m.group(1) if m else lbl

        number_of_duplicates = 0
        max_number = 0
        for exist_label in exist_labels:
            # If label is a duplicate of another label
            if re.fullmatch(check_if_dup, exist_label):
                exist_label_without_dup = get_base_label(exist_label)
                # Extract number from the dup suffix
                number_dup = int(exist_label.split()[-1][1:-1])
                exist_label = exist_label_without_dup
                # Used to keep track the max number of duplicates,
                # even if not all duplicates are loaded (or some
                # are renamed)
                if number_dup > max_number:
                    max_number = number_dup

            if ext and f"{label}[{ext}]" == exist_label:
                number_of_duplicates += 1
            elif ext is None and label == exist_label:
                number_of_duplicates += 1

        if ext:
            label = f"{label}[{ext}]"

        if number_of_duplicates > 0:
            label = f"{label} ({number_of_duplicates})"

        # It is possible to add data named "test (1)" and then
        # add another data named "test" and return_unique_name will see the
        # first test and assume the second is the duplicate, appending
        # "(1)" to the end. This overwrites the original data and
        # causes issues. This block alters the duplicate number to be something unique
        # (one more than the max number duplicate found)
        # if a duplicate is still found in data_collection.
        label_without_dup = get_base_label(label)

        if any(get_base_label(exist_label) == label_without_dup
               for exist_label in exist_labels):
            label = f"{label_without_dup} ({max_number + 1})"

        elif label not in exist_labels and label_without_dup not in exist_labels:
            # Reset label to base if items have been deleted
            label = label_without_dup

        return label

    def add_data_to_viewer(self, viewer_reference, data_label,
                           visible=True, clear_other_data=False):
        """
        Plots a data set from the data collection in the specific viewer.

        Parameters
        ----------
        viewer_reference : str
            The reference to the viewer defined with the ``reference`` key
            in the yaml configuration file.
        data_label : str
            The Glue data label found in the ``DataCollection``.
        visible : bool
            Whether the layer should be initialized as visibile.
        clear_other_data : bool
            Removes all other currently plotted data and only shows the newly
            defined data set.
        """
        if ('mosviz_row' in self.state.settings and
            not (self.get_viewer(
                self._jdaviz_helper._default_table_viewer_reference_name
            ).row_selection_in_progress) and
            self.data_collection[data_label].meta['mosviz_row'] !=
                self.state.settings['mosviz_row']):
            raise NotImplementedError("Intra-row plotting not supported. "
                                      "Please use the table viewer to change rows")

        viewer_item = self._get_viewer_item(viewer_reference)
        if viewer_item is None:
            raise ValueError(f"Could not identify viewer with reference {viewer_reference}")

        self.set_data_visibility(viewer_item, data_label, visible=visible, replace=clear_other_data)

    def remove_data_from_viewer(self, viewer_reference, data_label):
        """
        Removes a data set from the specified viewer.

        Parameters
        ----------
        viewer_reference : str
            The reference to the viewer defined with the ``reference`` key
            in the yaml configuration file.
        data_label : str
            The Glue data label found in the ``DataCollection``.
        """
        viewer_item = self._get_viewer_item(viewer_reference)
        viewer_id = viewer_item['id']
        viewer = self.get_viewer_by_id(viewer_id)

        [data] = [x for x in self.data_collection if x.label == data_label]

        viewer.remove_data(data)
        viewer._layers_with_defaults_applied = [layer_info for layer_info
                                                in getattr(viewer, '_layers_with_defaults_applied', [])  # noqa
                                                if layer_info['data_label'] != data.label]

        remove_data_message = RemoveDataMessage(data, viewer,
                                                viewer_id=viewer_id,
                                                sender=self)
        self.hub.broadcast(remove_data_message)

    def _data_id_from_label(self, label):
        """
        Retrieve the data item given the Glue ``DataCollection`` data label.

        Parameters
        ----------
        label : str
            Label associated with the ``DataCollection`` item. This is also the
            name shown in the data list.

        Returns
        -------
        dict
            The data item dictionary containing the id and name of the given
            data set.
        """
        for data_item in self.state.data_items:
            if data_item['name'] == label:
                return data_item['id']

    def get_viewer_ids(self, prefix=None):
        """Return a list of available viewer IDs.

        Parameters
        ----------
        prefix : str or `None`
            If not `None`, only return viewer IDs with given prefix
            (case-sensitive). Otherwise, all viewer IDs are returned.

        Returns
        -------
        vids : list of str
            Sorted list of viewer IDs.

        """
        all_keys = sorted(self._viewer_store.keys())

        if isinstance(prefix, str):
            vids = [k for k in all_keys if k.startswith(prefix)]
        else:
            vids = all_keys

        return vids

    def get_viewer_reference_names(self):
        """Return a list of available viewer reference names."""
        # Cannot sort because of None
        return [self._viewer_item_by_id(vid).get('reference') for vid in list(self._viewer_store)]

    def get_viewers_of_cls(self, cls):
        """Return a list of viewers of a specific class."""
        if isinstance(cls, str):
            cls_name = cls
        else:
            cls_name = cls.__name__
        return [viewer for viewer in list(self._viewer_store.values())
                if viewer.__class__.__name__ == cls_name]

    def _update_viewer_reference_name(
        self, old_reference, new_reference, update_id=False
    ):
        """
        Update viewer reference names.

        Viewer IDs will not be changed unless ``update_id`` is True.

        Parameters
        ----------
        old_reference : str
            The viewer reference name to be changed
        new_reference : str
            The viewer reference name to use instead of ``old_reference``
        update_id : bool, optional
            If True, update the viewer IDs as well as the viewer reference names.
        """
        if old_reference == new_reference:  # no-op
            return

        # ensure new reference is a string:
        new_reference = str(new_reference)

        viewer_reference_names = self.get_viewer_reference_names()

        if new_reference in viewer_reference_names:
            raise ValueError(f"Viewer with reference='{new_reference}' already exists.")

        if old_reference == 'imviz-0':
            raise ValueError(f"The default Imviz viewer reference "
                             f"'{old_reference}' cannot be changed.")

        if old_reference not in viewer_reference_names:
            raise ValueError(f"Viewer with reference='{old_reference}' does not exist.")

        # update the viewer item's reference name
        viewer_item = self._get_viewer_item(old_reference)
        viewer_item['reference'] = new_reference

        if viewer_item['name'] == old_reference:
            viewer_item['name'] = new_reference

        # optionally update the viewer IDs:
        if update_id:
            old_id = viewer_item['id']
            self._viewer_store[new_reference] = self._viewer_store.pop(old_id)
            self._viewer_store[new_reference]._reference_id = new_reference
            # Replace the containers rather than editing them in place: in-place
            # edits are not deferred by delay_callback, and the layout must not
            # reach the frontend naming an ID that the viewer items do not have.
            with delay_callback(self.state, 'viewer_items', 'viewer_icons', 'viewer_layout'):
                self.state.viewer_items = [dict(item, id=new_reference) if item['id'] == old_id
                                           else item for item in self.state.viewer_items]
                self.state.viewer_icons = {(new_reference if key == old_id else key): value
                                           for key, value in self.state.viewer_icons.items()}
                self.state.viewer_layout = rename_viewer(self.state.viewer_layout, old_id,
                                                         new_reference)
            viewer_item = self._viewer_item_by_id(new_reference)

        viewer_window = self._viewer_store[viewer_item['id']]._viewer_window
        viewer_window.id = viewer_item['id']
        viewer_window.reference = viewer_item['reference']
        viewer_window.name = viewer_item['name']

        if self.state.focus_viewer == old_reference:
            self.state.focus_viewer = new_reference

        # update the viewer name attributes on the helper:
        old_viewer_ref_attrs = [
            attr for attr in dir(self._jdaviz_helper)
            if attr.startswith('_default_') and
            getattr(self._jdaviz_helper, attr) == old_reference
        ]
        if old_viewer_ref_attrs:
            # if there is an attr to update, update it:
            setattr(self._jdaviz_helper, old_viewer_ref_attrs[0], new_reference)

        self.hub.broadcast(ViewerRenamedMessage(old_reference, new_reference, sender=self))

    def _get_first_viewer_reference_name(
            self,
            require_loaded_data=False,
            require_spectrum_viewer=False,
            require_spectrum_2d_viewer=False,
            require_table_viewer=False,
            require_flux_viewer=False,
            require_image_viewer=False,
            require_profile_viewer=False,
    ):
        """
        Return the viewer reference name of the first available viewer.
        Optionally use ``require_loaded_data`` to require that the
        viewer has loaded data, or e.g. ``require_spectrum_viewer``
        to require that the viewer supports spectrum visualization.
        """
        from jdaviz.configs.imviz.plugins.viewers import ImvizImageView
        from jdaviz.configs.specviz.plugins.viewers import Spectrum1DViewer, Spectrum2DViewer
        from jdaviz.configs.cubeviz.plugins.viewers import CubevizProfileView, CubevizImageView
        from jdaviz.configs.mosviz.plugins.viewers import (
            MosvizTableViewer, MosvizProfile2DView
        )
        from jdaviz.configs.rampviz.plugins.viewers import (
            RampvizImageView, RampvizProfileView
        )

        spectral_viewers = (Spectrum1DViewer, CubevizProfileView)
        spectral_2d_viewers = (Spectrum2DViewer, MosvizProfile2DView)
        table_viewers = (MosvizTableViewer, )
        image_viewers = (ImvizImageView, CubevizImageView, RampvizImageView)
        flux_viewers = (CubevizImageView, RampvizImageView)
        ramp_viewers = (RampvizProfileView, )

        for vid in self._viewer_store:
            viewer_item = self._viewer_item_by_id(vid)
            is_returnable = (
                (require_loaded_data and len(self._viewer_store[vid].layers)) or
                not require_loaded_data
            )
            if require_spectrum_viewer:
                if isinstance(self._viewer_store[vid], spectral_viewers) and is_returnable:
                    return viewer_item['reference']
            elif require_spectrum_2d_viewer:
                if isinstance(self._viewer_store[vid], spectral_2d_viewers) and is_returnable:
                    return viewer_item['reference']
            elif require_table_viewer:
                if isinstance(self._viewer_store[vid], table_viewers) and is_returnable:
                    return viewer_item['reference']
            elif require_image_viewer:
                if isinstance(self._viewer_store[vid], image_viewers) and is_returnable:
                    return viewer_item['reference']
            elif require_flux_viewer:
                if isinstance(self._viewer_store[vid], flux_viewers) and is_returnable:
                    return viewer_item['reference']
            elif require_profile_viewer:
                if isinstance(self._viewer_store[vid], ramp_viewers) and is_returnable:
                    return viewer_item['reference']
            else:
                if is_returnable:
                    return viewer_item['reference']

    def _viewer_by_id(self, vid):
        """
        Viewer instance by id.

        Parameters
        ----------
        vid : str
            The UUID associated with the parent viewer item dictionary.

        Returns
        -------
        `~glue_jupyter.bqplot.common.BqplotBaseView`
            The viewer class instance.
        """
        return self._viewer_store.get(vid)

    def _viewer_item_by_id(self, vid):
        """
        Retrieve a viewer item dictionary by id.

        Parameters
        ----------
        vid : str
            The UUID associated with the desired viewer item.

        Returns
        -------
        viewer_item : dict
            The dictionary containing the viewer instances and associated
            attributes.
        """
        return next((item for item in self.state.viewer_items
                     if item.get('id') == vid), None)

    def _viewer_by_reference(self, reference, fallback_to_id=False):
        """
        Viewer instance by reference defined in the yaml configuration file.

        Parameters
        ----------
        reference : str
            Reference for viewer defined in the yaml configuration file.

        Returns
        -------
        viewer : `~glue_jupyter.bqplot.common.BqplotBaseView`
            The viewer class instance.
        """
        viewer_item = self._viewer_item_by_reference(reference)

        if viewer_item is None and fallback_to_id:
            return self._viewer_by_id(reference)

        return self._viewer_store[viewer_item['id']]

    def _viewer_item_by_reference(self, reference):
        """
        Retrieve a viewer item dictionary by reference.

        Parameters
        ----------
        reference : str
            Reference for viewer defined in the yaml configuration file.

        Returns
        -------
        viewer_item : dict
            The dictionary containing the viewer instances and associated
            attributes.
        """
        return next((item for item in self.state.viewer_items
                     if item.get('reference') == reference), None)

    def _get_viewer_item(self, ref_or_id):
        """
        Retrieve a viewer item dictionary by reference or id (trying reference first).

        Parameters
        ----------
        ref_or_id : str
            Reference or ID for viewer defined in the yaml configuration file.

        Returns
        -------
        viewer_item : dict
            The dictionary containing the viewer instances and associated
            attributes.
        """
        if isinstance(ref_or_id, dict):
            return ref_or_id

        viewer_item = self._viewer_item_by_reference(ref_or_id)
        if viewer_item is None:  # Maybe they mean the ID
            viewer_item = self._viewer_item_by_id(ref_or_id)
        return viewer_item

    def _check_valid_subset_label(self, subset_name, raise_if_invalid=True):
        """Check that `subset_name` is a valid choice for a subset name. This
        check is run when renaming subsets.

        A valid subset name must not be the name of another subset in the data
        collection (case insensitive? there cant be a subset 1 and a Subset 1.)
        The name may match a subset in the data collection if it the current
        active selection (i.e the renaming is not really a renaming, it is
        just keeping the old name, which is valid).

        Unlike dataset names, the attempted renaming of a subset to an existing
        subset label will not append a number (e.g Subset 1 repeated because
        Subset 1(1)). If the name exists, a warning will be raised and the
        original subset name will be returned.

        """

        # get active selection, if there is one
        if self.session.edit_subset_mode.edit_subset == []:
            subset_selected = None
        else:
            subset_selected = self.session.edit_subset_mode.edit_subset[0].label

        # Create a copy of reserved labels to check against, excluding the current
        # selection label, to allow subsets to keep their current name
        reserved_labels_to_check = set(self._reserved_labels)
        if subset_selected in reserved_labels_to_check:
            reserved_labels_to_check.remove(subset_selected)

        # now check `subset_name` against list of non-active current subset labels
        # and warn and return if it is
        if subset_name in reserved_labels_to_check:
            if raise_if_invalid:
                raise ValueError("Cannot rename subset to name of an existing subset"
                                 f" or data item: ({subset_name}).")
            return False

        elif not subset_name.replace(" ", "").isalnum():
            if raise_if_invalid:
                raise ValueError("Subset labels must be purely alphanumeric")
            return False

        else:
            split_label = subset_name.split(" ")
            if len(split_label) > 1:
                if split_label[0] == "Subset" and split_label[1].isdigit():
                    if raise_if_invalid:
                        raise ValueError("The pattern 'Subset N' is reserved for "
                                         "auto-generated labels")
                    return False

        return True

    def _rename_subset(self, old_label, new_label, subset_group=None, check_valid=True):
        # Change the label of a subset, making sure it propagates to as many places as it can
        # I don't think there's an easier way to get subset_group by label, it's just a tuple
        if subset_group is None:
            for s in self.data_collection.subset_groups:
                if s.label == old_label:
                    subset_group = s
                    break
            # If we couldn't find a matching subset group, raise an error
            else:
                raise ValueError(f"No subset named {old_label} to rename")

        # Set flag to indicate rename is in progress
        # This allows handlers to skip processing during renames
        self._renaming_subset = True
        try:
            if check_valid:
                if self._check_valid_subset_label(new_label):
                    subset_group.label = new_label
            else:
                subset_group.label = new_label

            # Update layer icon
            self._update_layer_icons(old_label, new_label)

            # Updated derived data if applicable
            self._rename_derived_data(old_label, new_label, 'subset')

            # ensure that things waiting to be batch processed are renamed as well
            delayed_labels = self._jdaviz_helper._delayed_show_in_viewer_labels
            for key in list(delayed_labels):
                if old_label in key:
                    new_key = key.replace(old_label, new_label)
                    delayed_labels[new_key] = delayed_labels.pop(key)

        finally:
            self._renaming_subset = False

        self.hub.broadcast(SubsetRenameMessage(subset_group, old_label, new_label, sender=self))

    def _reparent_subsets(self, old_parent, new_parent=None):
        '''
        Re-parent subsets that belong to the specified data

        Parameters
        ----------
        old_parent : glue.core.Data, str
            The item from the data collection off of which to move the subset definitions.

        new_parent : glue.core.Data, str
            The item from the data collection to make the new parent. If None, the first
            item in the data collection that doesn't match ``old_parent`` will be chosen.
        '''
        from astropy.wcs.utils import pixel_to_pixel
        from jdaviz.configs.imviz.wcs_utils import get_compass_info

        if isinstance(old_parent, str):
            old_parent = self.data_collection[old_parent]

        if isinstance(new_parent, str):
            new_parent = self.data_collection[new_parent]
        elif new_parent is None:
            # only data of the same dimensionality that is not a catalog can take over the
            # subset definitions (e.g. a spectral subset cannot move to a catalog table)
            catalog_importers = ('SourceCatalogImporter', 'SpectralLinesImporter',
                                 'GenericCatalogImporter')
            for data in self.data_collection:
                if (data is not old_parent and data.ndim == old_parent.ndim
                        and data.meta.get('_importer') not in catalog_importers):
                    new_parent = data
                    break

        if new_parent is None:
            # nothing to move the subset definitions to, so remove the subsets that
            # are defined on old_parent rather than leaving them on soon-to-be-removed data
            labels = [key for key, subset_list in self.get_subsets(simplify_spectral=False).items()
                      if any(subset['subset_state'].attributes[0].parent is old_parent
                             for subset in subset_list)]
            if labels:
                self.delete_subsets(labels)
            return

        # Set subset attributes to match a remaining data collection member, using get_subsets to
        # get components of composite subsets.
        for key, subset_list in self.get_subsets(simplify_spectral=False).items():
            # Get the subset group entry for later. Unfortunately can't just index on label.
            [subset_group] = [sg for sg in self.data_collection.subset_groups if sg.label == key]

            for subset in subset_list:
                subset_state = subset['subset_state']
                # Only reparent if needed
                if subset_state.attributes[0].parent is old_parent:
                    for att in ("att", "xatt", "yatt", "x_att", "y_att"):
                        if hasattr(subset_state, att):
                            subset_att = getattr(subset_state, att)
                            data_components = new_parent.components
                            if subset_att not in data_components:
                                cid = [c for c in data_components if c.label == subset_att.label]
                                if len(cid):
                                    cid = cid[0]
                                    setattr(subset_state, att, cid)

                    # Translate bounds through WCS if needed
                    if (self.config in ("imviz", "deconfigged")
                        and self._jdaviz_helper.plugins.get("Orientation")
                            and self._jdaviz_helper.plugins["Orientation"].align_by == "WCS"):

                        # Default shape for WCS-only layers is 10x10, but it doesn't really matter
                        # since we only need the angles.
                        old_angle, _, old_flip = get_compass_info(old_parent.coords, (10, 10))[-3:]
                        new_angle, _, new_flip = get_compass_info(new_parent.coords, (10, 10))[-3:]
                        if old_flip != new_flip:
                            # Note that this won't work for an irregular/assymetric region if we
                            # ever implement those.
                            relative_angle = 180 - new_angle - old_angle
                        else:
                            relative_angle = new_angle - old_angle

                        # Get the correct link to use for translation
                        roi = subset_state.roi
                        old_xc, old_yc = subset_state.center()
                        if isinstance(roi, (CircularROI, CircularAnnulusROI, EllipticalROI)):
                            # Convert center
                            x, y = pixel_to_pixel(old_parent.coords, new_parent.coords,
                                                  roi.xc, roi.yc)
                            subset_state.move_to(x, y)

                            for att in ("radius", "inner_radius", "outer_radius",
                                        "radius_x", "radius_y"):
                                # Hacky way to get new radii with point on edge of circle
                                # Do we need to worry about using x for the radius conversion for
                                # radius_y if there is distortion?
                                r = getattr(roi, att, None)
                                if r is not None:
                                    dummy_x = old_xc + r
                                    x2, y2 = pixel_to_pixel(old_parent.coords, new_parent.coords,
                                                            dummy_x, old_yc)
                                    # Need to use x and y in this radius calculation because the
                                    # new orientation is likely rotated compared to the original.
                                    new_radius = np.sqrt((x2 - x)**2 + (y2 - y)**2)
                                    setattr(roi, att, new_radius)

                        elif isinstance(roi, RectangularROI):
                            x1, y1 = pixel_to_pixel(old_parent.coords, new_parent.coords,
                                                    roi.xmin, roi.ymin)
                            x2, y2 = pixel_to_pixel(old_parent.coords, new_parent.coords,
                                                    roi.xmin, roi.ymax)
                            x3, y3 = pixel_to_pixel(old_parent.coords, new_parent.coords,
                                                    roi.xmax, roi.ymin)

                            # Calculate new width and height from possibly rotated result
                            new_half_width = np.sqrt((x3-x1)**2 + (y3-y1)**2) * 0.5
                            new_half_height = np.sqrt((x2-x1)**2 + (y2-y1)**2) * 0.5

                            # Convert center
                            new_center = pixel_to_pixel(old_parent.coords, new_parent.coords,
                                                        old_xc, old_yc)

                            # New min/max before applying theta
                            roi.xmin = new_center[0] - new_half_width
                            roi.xmax = new_center[0] + new_half_width
                            roi.ymin = new_center[1] - new_half_height
                            roi.ymax = new_center[1] + new_half_height

                        # Account for rotation between orientations
                        if hasattr(roi, "theta"):
                            fac = 1.0 if (old_flip != new_flip) else -1.0
                            roi.theta = (fac * (np.deg2rad(relative_angle) - roi.theta)) % (2 * np.pi)  # noqa: E501

                    elif isinstance(subset_group.subset_state, RangeSubsetState):
                        range_state = subset_group.subset_state
                        wcs_index = (new_parent.coords.world_n_dim - 1 -
                                     new_parent.meta['spectral_axis_index'])
                        cur_unit = u.Unit(old_parent.coords.world_axis_units[wcs_index])
                        new_unit = u.Unit(new_parent.coords.world_axis_units[wcs_index])
                        if cur_unit is not new_unit:
                            range_state.lo, range_state.hi = cur_unit.to(new_unit, [range_state.lo,
                                                                                    range_state.hi])

            # Force subset plugin to update bounds and such
            for subset in subset_group.subsets:
                subset_message = SubsetUpdateMessage(sender=subset)
                self.hub.broadcast(subset_message)

    def vue_set_viewer_layout(self, layout):
        """Validate and store a user-originated canonical viewer layout."""
        viewer_ids = [item['id'] for item in self.state.viewer_items]
        self.state.viewer_layout = self._validate_user_viewer_layout(layout, viewer_ids)

    def _reject_viewer_layout_edit(self):
        """Tell the browser to roll back an optimistic edit that Python did not accept.

        A rejected edit may leave the accepted layout unchanged, so the ordinary
        trait update cannot carry that signal.
        """
        self.viewer_layout_reset += 1

    def _validate_user_viewer_layout(self, layout, viewer_ids):
        try:
            return validate_and_normalize(layout, viewer_ids=viewer_ids)
        except ViewerLayoutError:
            self._reject_viewer_layout_edit()
            raise

    def vue_close_viewer(self, event):
        """Validate a browser close request, including its post-close layout."""
        cid = event.get('viewerId')
        viewer_item = self._viewer_item_by_id(cid)
        if viewer_item is None:
            self._reject_viewer_layout_edit()
            return
        if viewer_item.get('closable') is False:
            self._reject_viewer_layout_edit()
            raise ViewerLayoutError(f"Viewer {cid!r} cannot be closed from the layout")

        next_layout = self._validate_user_viewer_layout(
            event.get('layout'),
            [item['id'] for item in self.state.viewer_items if item['id'] != cid])
        self._remove_viewer_item(viewer_item, next_layout)

    def vue_destroy_viewer_item(self, cid):
        """Remove a viewer by ID, including viewers protected from UI closure."""
        viewer_item = self._viewer_item_by_id(cid)
        if viewer_item is None:
            return
        self._remove_viewer_item(viewer_item, remove_viewer(self.state.viewer_layout, cid))

    def _remove_viewer_item(self, viewer_item, next_layout):
        """Apply a validated removal to the layout, registry, and viewer metadata."""
        cid = viewer_item['id']
        with delay_callback(self.state, 'viewer_layout', 'viewer_items',
                            'viewer_icons', 'focus_viewer'):
            self.state.viewer_layout = next_layout
            self.state.viewer_items = [item for item in self.state.viewer_items
                                       if item['id'] != cid]

            if cid in self.state.viewer_icons:
                self.state.viewer_icons = {key: value
                                           for key, value in self.state.viewer_icons.items()
                                           if key != cid}

            if self.state.focus_viewer in (cid, viewer_item.get('reference')):
                self.state.focus_viewer = ''

        # Also remove the viewer from the stored viewer instance dictionary
        self._viewer_store.pop(cid, None)

        self.hub.broadcast(ViewerRemovedMessage(cid, sender=self))

    def vue_change_reference_data(self, event):
        self._change_reference_data(
            self._get_data_item_by_id(event['item_id'])['name'],
            viewer_id=self._get_viewer_item(event['id'])['name']
        )

    def set_data_visibility(self, viewer_reference, data_label, visible=True, replace=False):
        """
        Set the visibility of the layers corresponding to ``data_label`` in a given viewer.

        Parameters
        ----------
        viewer_reference : str
            Reference (or ID) of the viewer
        data_label : str
            Label of the data to set the visibility. If not already loaded in the viewer, the
            data will automatically be loaded before setting the visibility
        visible : bool
            Whether to set the layer(s) to visible.
        replace : bool
            Whether to disable the visibility of all other layers in the viewer
        """
        # During batch_load, defer viewer assignment until after linking completes.
        # Only defer at the outermost batch_load level (== 1). Nested batch_loads
        # (level > 1, e.g. a plugin live-update triggered inside import_region) are
        # already handled by _delayed_show_in_viewer_labels in template_mixin, so
        # intercepting them here as well would cause double-deferral and wrong layer ordering.
        if getattr(self._jdaviz_helper, '_in_batch_load', 0) == 1:
            self._jdaviz_helper.pending_set_data_visibility.append({
                'viewer_reference': viewer_reference,
                'data_label': data_label,
                'visible': visible,
                'replace': replace
            })
            return

        viewer_item = self._get_viewer_item(viewer_reference)
        viewer_id = viewer_item['id']
        viewer = self.get_viewer_by_id(viewer_id)

        # if the data_label is in the app, but not loaded in the viewer, automatically load it first
        viewer_data_labels = [layer.layer.label for layer in viewer.layers]
        layers_finalized_message = None
        if data_label not in viewer_data_labels:
            dc_labels = [data.label for data in self.data_collection]
            if data_label not in dc_labels:
                if os.path.exists(data_label):
                    raise ValueError(f'The data label "{data_label}" is not available '
                                     f'to add to the viewer, but it does specify a file path. '
                                     f'If you intended to load the data from that file, use the '
                                     f'`load_data` method or similar.')
                raise ValueError(
                    f"No data item found with label '{data_label}'. Label must be one "
                    "of:\n\t" + "\n\t".join(dc_labels))

            data = self.data_collection[data_label]

            # set the original color based on metadata preferences, if provided, and otherwise
            # based on the color-cycler
            # NOTE: this is intentionally not a single line to avoid incrementing the color-cycler
            # unless it is used
            color = data.meta.get('_default_color')
            if color is None:
                # check if this is a source catalog/scatter layer and use
                # scatter_color_cycler, which has brighter colors for overplotting
                # on images
                is_source_catalog = data.meta.get('_importer') == 'SourceCatalogImporter'
                if is_source_catalog and hasattr(viewer, 'scatter_color_cycler'):
                    color = viewer.scatter_color_cycler()
                else:
                    color = viewer.color_cycler()

            # `cmap_bad` is an image layer state attribute that specifies the RGBA tuple
            # assigned to pixels with nans, without data, or outside of the bounds;
            # in matplotlib `Colormap` terms, these are "bad" values. the jdaviz default will
            # set "bad" pixels to be fully transparent (though technically "transparent black").
            cmap_bad = (0, 0, 0, 0)

            viewer.add_data(data, percentile=95, color=color, cmap_bad=cmap_bad)

            # Specviz removes the data from collection in viewer.py if flux unit incompatible.
            if data_label not in self.data_collection:
                return

            viewer.set_plot_axes()

            add_data_message = AddDataMessage(data, viewer,
                                              viewer_id=viewer_id,
                                              sender=self)
            self.hub.broadcast(add_data_message)

            layers_finalized_message = LayersFinalizedMessage(data, viewer,
                                                              viewer_id=viewer_id,
                                                              sender=self)

        assoc_children = self._get_assoc_data_children(data_label)

        # set visibility state of all applicable layers
        for layer in viewer.layers:
            layer_is_wcs_only = getattr(layer.layer, 'meta', {}).get(_wcs_only_label, False)
            if layer.layer.data.label in [data_label] + assoc_children:
                if layer_is_wcs_only:
                    layer.visible = False
                    layer.update()
                elif visible and not layer.visible:
                    layer.visible = True
                    layer.update()
                else:
                    layer.visible = visible

        # if replace, do another loop (we do a second loop to ensure the visible layer is added
        # first BEFORE other layers are removed)
        if replace:
            for layer in viewer.layers:
                if layer.layer.data.label != data_label:
                    layer.visible = False

        # if Data has children, update their visibilities to match Data:
        available_plugins = [tray_item['name'] for tray_item in self.state.tray_items]
        for child in assoc_children:
            if child not in viewer.data_menu.data_labels_loaded:
                self.add_data_to_viewer(viewer.reference, child, visible=visible)

            if 'g-data-quality' in available_plugins and visible:
                # if we're adding a DQ layer to a viewer, make sure that
                # the layer is appropriately colormapped as DQ:
                data_quality_plugin = self.get_tray_item_from_name('g-data-quality')
                old_viewer = data_quality_plugin.viewer_selected
                data_quality_plugin.viewer_selected = viewer.reference
                data_quality_plugin.science_layer_selected = data_label
                data_quality_plugin.dq_layer_selected = child
                data_quality_plugin.init_decoding(viewers=[viewer])
                data_quality_plugin.viewer_selected = old_viewer

        for layer in viewer.layers:
            if layer.layer.data.label in assoc_children:
                if visible and not layer.visible:
                    layer.visible = True
                    layer.update()
                else:
                    layer.visible = visible

        # Sets the plot axes labels to be the units of the most recently
        # active data.
        viewer_data_labels = [layer.layer.label for layer in viewer.layers]
        if len(viewer_data_labels) > 0:
            # This "if" is nested on purpose to make parent "if" available
            # for other configs in the future, as needed.
            if self.config == 'imviz':
                viewer.on_limits_change()  # Trigger compass redraw
        if layers_finalized_message is not None:
            self.hub.broadcast(layers_finalized_message)

    def data_item_remove(self, data_label):
        data = self.data_collection[data_label]
        orientation_plugin = self._jdaviz_helper.plugins.get("Orientation")
        if orientation_plugin is not None and orientation_plugin.align_by == "WCS":
            from jdaviz.configs.imviz.plugins.orientation.orientation import (
                default_orientation_label)
            orient = orientation_plugin.orientation.selected
            if orient == data_label or (orient in self.data_collection.labels and
                                        self.data_collection[orient].ndim != data.ndim):
                # image (2D) and cube (3D) subsets are re-parented to the default
                # orientation layer of their own kind
                orient = default_orientation_label(data.ndim)
            if orient not in self.data_collection.labels:
                orient = None
            self._reparent_subsets(data, new_parent=orient)
        else:
            self._reparent_subsets(data)

        # Make sure the data isn't loaded in any viewers and isn't the selected orientation
        for viewer_id, viewer in list(self._viewer_store.items()):
            if orientation_plugin is not None and self._align_by == 'wcs':
                if hasattr(viewer.state, 'reference_data') and viewer.state.reference_data is not None: # noqa
                    if viewer.state.reference_data.label == data_label:
                        viewer_base_label = default_orientation_label(
                            viewer_orientation_ndim(viewer))
                        if viewer_base_label in self.data_collection.labels:
                            self._change_reference_data(viewer_base_label, viewer_id)
            self.remove_data_from_viewer(viewer_id, data_label)

            if len(viewer.layers) != 0 and getattr(viewer.state, 'reference_data', '') is None:
                data_to_remove = [other_data.label for other_data in self.data_collection
                                  if other_data.label in viewer.data_menu.data_labels_loaded and
                                  other_data.label != data_label]

                _ = [self.remove_data_from_viewer(viewer_id, data_label)
                     for data_label in data_to_remove]

                snackbar_message = SnackbarMessage(
                    f"Reference data for viewer '{viewer_id}' was removed from the app. "
                    f"The viewer no longer supports the following data: "
                    f"{', '.join(data_to_remove)}.",
                    sender=self, color="warning")
                self.hub.broadcast(snackbar_message)

        data_to_remove = self.data_collection[data_label]
        if self.config != 'mosviz':
            data_needing_relinking = []
            for link in self.data_collection.external_links:
                if hasattr(link, 'data1') and hasattr(link, 'data2'):
                    if data_to_remove == link.data1:
                        data_needing_relinking.append(link.data2)
                    elif data_to_remove == link.data2:
                        data_needing_relinking.append(link.data1)

                # ComponentsLink has comp_from and comp_to instead of data1 and data2,
                # and is currently used in linking for Source Catalog
                elif hasattr(link, 'comp_from') and hasattr(link, 'comp_to'):
                    if data_to_remove == link.comp_from.data:
                        data_needing_relinking.append(link.comp_to.data)
                    elif data_to_remove == link.comp_to.data:
                        data_needing_relinking.append(link.comp_from.data)

        self.data_collection.remove(data_to_remove)

        if self.config != 'mosviz':
            for data in data_needing_relinking:
                self._link_new_data_by_component_type(data.label)

        # If there are two or more datasets left we need to link them back together if anything
        # was linked only through the removed data.
        if orientation_plugin is not None:
            if (len(self.data_collection) > 1 and
                    len(self.data_collection.external_links) < len(self.data_collection) - 1):
                orientation_plugin._obj._link_image_data()
                # Hack to restore responsiveness to imviz layers
                for viewer_ref in self.get_viewer_reference_names():
                    viewer = self.get_viewer(viewer_ref)
                    loaded_layers = [layer.layer.label for layer in viewer.layers if
                                     "Subset" not in layer.layer.label and layer.layer.label
                                     not in orientation_plugin.orientation.labels]
                    if len(loaded_layers):
                        self.remove_data_from_viewer(viewer_ref, loaded_layers[-1])
                        self.add_data_to_viewer(viewer_ref, loaded_layers[-1])

    def vue_close_snackbar_message(self, event):
        """
        Callback to close a message in the snackbar when the "close"
        button is clicked.
        """
        self.state.snackbar_queue.close_current_message(self.state)

    def vue_call_viewer_method(self, event):
        viewer_id, method = event['id'], event['method']
        args = event.get('args', [])
        kwargs = event.get('kwargs', {})
        return getattr(self._viewer_store[viewer_id], method)(*args, **kwargs)

    def vue_search_item_clicked(self, event):
        attr, label = event['attr'], event['label']
        if attr == 'data_menus':
            item = self._jdaviz_helper.viewers[label].data_menu
        else:
            item = getattr(self._jdaviz_helper, attr)[label]
        if label == 'About':
            item.show_popup()
        elif attr == 'data_menus':
            item.open_menu()
        else:
            kw = {'scroll_to': item._obj._sidebar == 'plugins'} if attr == 'plugins' else {}  # noqa
            item.open_in_tray(**kw)

    def print_external_links(self):
        for link in self.data_collection.external_links:
            try:
                print(f"{link.__class__.__name__} {link.data1.label}:{link.cids1[0]}({getattr(link.cids1[0], '_component_type', 'undefined')}) <--> {link.data2.label}:{link.cids2[0]}({getattr(link.cids2[0], '_component_type', 'undefined')})")  # noqa: E501
            except Exception:
                print(f"{link.__class__.__name__} {str(link)}")

    def _get_data_item_by_id(self, data_id):
        return next((x for x in self.state.data_items
                     if x['id'] == data_id), None)

    def _update_existing_data_in_dc(self, msg, data_added):
        """
        Update the ``existing_data_in_dc`` state list to reflect
        whether data with a given label is in the internal ``DataCollection``.

        Parameters
        ----------
        msg : `~glue.core.message.DataCollectionAddMessage` or
              `~glue.core.message.DataCollectionDeleteMessage`
            The Glue data collection add or delete message containing
            information about the new or removed data.
        data_added : bool
            Whether data was added or removed from the ``DataCollection``.
        """
        data_hash = msg.data.meta.get('_data_hash', None)
        if data_hash is None:
            return
        # Need to make a copy to ensure traitlets notices the change
        new_existing_data_in_dc = self.existing_data_in_dc.copy()

        if data_added:
            new_existing_data_in_dc.append(data_hash)
        else:
            if data_hash in new_existing_data_in_dc:
                new_existing_data_in_dc.remove(data_hash)

        self.existing_data_in_dc = new_existing_data_in_dc

    def _on_data_added(self, msg):
        """
        Callback for when data is added to the internal ``DataCollection``.
        Adds a new data item dictionary to the ``data_items`` state list and
        links the new data to any compatible previously loaded data.

        Parameters
        ----------
        msg : `~glue.core.message.DataCollectionAddMessage`
            The Glue data collection add message containing information about
            the new data.
        """
        # We don't need to link the first data to itself
        if len(self.data_collection) > 1:
            self._link_new_data()
        data_item = self._create_data_item(msg.data)
        self.state.data_items.append(data_item)
        self._reserved_labels.add(msg.data.label)

        self._update_existing_data_in_dc(msg, data_added=True)

    def _clear_object_cache(self, data_label=None):
        if data_label is None:
            self._get_object_cache.clear()
        else:
            # keys are (data_label, statistic) tuples
            self._get_object_cache = {k: v for k, v in self._get_object_cache.items()
                                      if k[0] != data_label}

    def _on_data_deleted(self, msg):
        """
        Callback for when data is removed from the internal ``DataCollection``.
        Removes the data item dictionary in the ``data_items`` state list.

        Parameters
        ----------
        msg : `~glue.core.message.DataCollectionAddMessage`
            The Glue data collection add message containing information about
            the new data.
        """
        # detach the removed entry from any parent/child associations so that
        # remaining layers are not displayed as children of a non-existent parent
        self._remove_assoc_data(msg.data.label)

        for data_item in self.state.data_items:
            if data_item['name'] == msg.data.label:
                self.state.data_items.remove(data_item)

        self._clear_object_cache(msg.data.label)

        self._update_existing_data_in_dc(msg, data_added=False)

    def _create_data_item(self, data):
        ndims = len(data.shape)
        wcsaxes = data.meta.get('WCSAXES', None)
        wcs_only = data.meta.get(_wcs_only_label, False)
        if wcsaxes is None:
            # then we'll need to determine type another way, we want to avoid
            # this when we can though since its not as cheap
            component_ids = [str(c) for c in data.component_ids()]

        if wcs_only:
            typ = 'wcs-only'
        elif data.label == 'MOS Table':
            typ = 'table'
        elif 'Trace' in data.meta:
            typ = 'trace'
        elif ndims == 1:
            typ = '1d spectrum'
        elif ndims == 2 and wcsaxes is not None:
            if wcsaxes == 3:
                typ = '2d spectrum'
            elif wcsaxes == 2:
                typ = 'image'
            else:
                typ = 'unknown'
        elif ndims == 2 and wcsaxes is None:
            typ = '2d spectrum' if 'Wavelength' in component_ids else 'image'
        elif ndims == 3:
            typ = 'cube'
        else:
            typ = 'unknown'

        # we'll expose any information we need here.  For "meta", not all entries are guaranteed
        # to be serializable, so we'll just send those that we need.

        def _expose_meta(key):
            """
            Whether to expose this metadata entry from the glue data object to the vue-frontend
            via the data-item, based on the dictionary key.
            """
            if key in ('plugin', 'mosviz_row'):
                # mosviz_row is used to hide entries from the spectrum1d/2d viewers if they
                # do not correspond to the currently selected row
                return True
            if key.lower().startswith(f'_{self.config}'):
                # other internal metadata (like lcviz's '_LCVIZ_EPHEMERIS')
                # _LCVIZ_EPHEMERIS is used in lcviz to only display data phased to a specific
                # ephemeris in the appropriate viewer
                return True
            return False

        return {
            'id': str(uuid.uuid4()),
            'name': data.label,
            'locked': False,
            'ndims': data.ndim,
            'type': typ,
            'has_wcs': data_has_valid_wcs(data),
            'is_astrowidgets_markers_table': (self.config == "imviz") and layer_is_table_data(data),
            'meta': {k: v for k, v in data.meta.items() if _expose_meta(k)},
            'children': [],
            'parent': None,
        }

    def _next_viewer_num(self, prefix):
        all_vids = self.get_viewer_ids(prefix=prefix)
        if len(all_vids) == 0:
            return 0

        # Assume name-num format
        last_vid = all_vids[-1]
        last_num = int(last_vid.split('-')[-1])
        return last_num + 1

    def _create_viewer_item(self, viewer, vid=None, name=None, reference=None,
                            open_data_menu_if_empty=True):
        """
        Convenience method for generating viewer item dictionaries.

        Parameters
        ----------
        viewer : `~glue_jupyter.bqplot.common.BqplotBaseView`
            The ``Bqplot`` viewer instance.
        vid : str or `None`, optional
            The ID of the viewer.
        name : str or `None`, optional
            The name shown in the viewer tab.
            If `None`, it is the same as viewer ID.
        reference : str, optional
            The reference associated with this viewer as defined in the yaml
            configuration file.
        open_data_menu_if_empty : bool, optional
            Whether the data menu should be opened when creating the viewer if the viewer is
            empty.  Pass this as False if immediately populating the viewer.
        Returns
        -------
        dict
            Dictionary containing information for this viewer item.
        """
        if vid is None:
            pfx = self.state.settings.get('configuration', str(name))
            n = self._next_viewer_num(pfx)
            vid = f"{pfx}-{n}"

        # There is a viewer.LABEL inherited from glue-jupyter but there was
        # objection in using it here because it is not hidden, so we use our
        # own attribute instead.
        viewer._reference_id = vid  # For reverse look-up

        if vid not in self.state.viewer_icons:
            self.state.viewer_icons = {**self.state.viewer_icons,
                                       vid: len(self.state.viewer_icons) + 1}
            # for some reason that state callback is not triggering this
            self.hub.broadcast(IconsUpdatedMessage('viewer',
                                                   self.state.viewer_icons,
                                                   sender=self)
                               )

        reference_data = getattr(viewer.state, 'reference_data', None)
        reference_data_label = getattr(reference_data, 'label', None)
        linked_by_wcs = getattr(viewer.state, 'linked_by_wcs', False)

        from jdaviz.configs.default.plugins.viewers import JdavizViewerWindow
        viewer_container = JdavizViewerWindow(viewer, app=self, reference=reference, name=name)
        viewer._viewer_window = viewer_container

        # Cubeviz viewers and the default Imviz viewer cannot be closed from the UI.
        protected = self.config == 'cubeviz' or (self.config == 'imviz' and vid == 'imviz-0')

        return {
            'id': vid,
            'reference': reference or name or vid,
            'name': name or vid,
            'closable': not protected,
            'widget': "IPY_MODEL_" + viewer_container.model_id,
            'api_methods': viewer._data_menu.api_methods if hasattr(viewer, '_data_menu') else [],
            'reference_data_label': reference_data_label,
            'canvas_angle': 0,  # canvas rotation clockwise rotation angle in deg
            'canvas_flip_horizontal': False,  # canvas rotation horizontal flip
            'collapse': True,
            'linked_by_wcs': linked_by_wcs,
        }

    def _on_new_viewer(self, msg, vid=None, name=None, add_layers_to_viewer=False,
                       open_data_menu_if_empty=True):
        """
        Callback for when the `~jdaviz.core.events.NewViewerMessage` message is
        raised. This method asks the application handler to generate a new
        viewer and then created the associated stack and viewer items.

        Parameters
        ----------
        msg : `~jdaviz.core.events.NewViewerMessage`
            The message received from the ``Hub`` broadcast.

        vid : str or `None`
            ID of the viewer. If `None`, it is auto-generated
            from configuration settings.

        name : str or `None`
            Name of the viewer. If `None`, it is auto-generated
            from class name.

        open_data_menu_if_empty : bool, optional
            Whether the data menu should be opened when creating the viewer if the viewer is
            empty.  Pass this as False if immediately populating the viewer.

        Returns
        -------
        viewer : `~glue_jupyter.bqplot.common.BqplotBaseView`
            The new viewer instance.
        """
        if vid is not None:
            if not isinstance(vid, str) or not vid:
                raise ViewerLayoutError('Viewer ID must be a non-empty string')
            if vid in self._viewer_store:
                raise ViewerLayoutError(f"Viewer ID {vid!r} already exists")

        viewer = self._application_handler.new_data_viewer(
            msg.cls, data=msg.data, show=False)
        # Vue template widgets can default to no layout (ipyvue >= 1.13).
        if viewer.figure_widget.layout is None:
            viewer.figure_widget.layout = Layout()
        viewer.figure_widget.layout.height = '100%'

        linked_by_wcs = self._align_by == 'wcs'

        # NOTE: ``linked_by_wcs`` lives in FreezableBqplotImageViewerState, which is
        # shared by image, cube, and 2D spectrum viewers. Only image and cube viewers
        # support WCS linking with the Orientation plugin (see link_image_data),
        # so this flag must only ever be set True for those, not 2d spectrum viewers.
        if (hasattr(viewer.state, 'linked_by_wcs') and viewer_supports_orientation(viewer)):
            orientation_plugin = self._jdaviz_helper.plugins.get('Orientation', None)
            if orientation_plugin is not None:
                from jdaviz.configs.imviz.plugins.orientation.orientation import default_orientation_label  # noqa
                # image and cube viewers are aligned independently, so a new viewer
                # is only WCS linked once the default orientation layer of its kind exists
                linked_by_wcs = (orientation_plugin.align_by.selected == 'WCS' and
                                 default_orientation_label(viewer_orientation_ndim(viewer))
                                 in self.data_collection.labels)
            elif len(self._viewer_store) and hasattr(self._jdaviz_helper, 'default_viewer'):
                # The plugin would only not exist for instances of Imviz where the user has
                # intentionally removed the Orientation plugin, but in that case we will
                # adopt "linked_by_wcs" from the first (assuming all are the same)
                # NOTE: deleting the default viewer is forbidden both by API and UI, but if
                # for some reason that was the case here, linked_by_wcs will default to False
                linked_by_wcs = self._jdaviz_helper.default_viewer._obj.glue_viewer.state.linked_by_wcs  # noqa
            else:
                linked_by_wcs = False
            viewer.state.linked_by_wcs = linked_by_wcs

        if msg.x_attr is not None:
            x = msg.data.id[msg.x_attr]
            viewer.state.x_att = x

        # Create the viewer item dictionary
        if name is None:
            name = vid
        new_viewer_item = self._create_viewer_item(
            viewer=viewer, vid=vid, name=name, reference=name,
            open_data_menu_if_empty=open_data_menu_if_empty
        )

        if self.config == 'imviz':
            # NOTE: if ever extending image rotation beyond imviz or adding non-image viewers
            # to imviz: this currently assumes that the helper has a default_viewer and that is an
            # image viewer
            ref_data = self._jdaviz_helper.default_viewer._obj.glue_viewer.state.reference_data
            new_viewer_item['reference_data_label'] = getattr(ref_data, 'label', None)

            if hasattr(viewer, 'reference'):
                viewer.state.reference_data = ref_data

        vid = new_viewer_item['id']
        # New viewers go below the existing layout in configurations with loaders
        # and beside it otherwise. The layout model itself holds no placement policy.
        next_layout = add_viewer(
            self.state.viewer_layout, vid,
            container='column' if self.config != 'mosviz' else 'row')

        # Store the glupyter viewer object so we can access the add and remove
        # data methods in the future
        self._viewer_store[vid] = viewer

        # Update metadata and geometry as one converged state.
        with delay_callback(self.state, 'viewer_layout', 'viewer_items'):
            self.state.viewer_items = [*self.state.viewer_items, new_viewer_item]
            self.state.viewer_layout = next_layout

        if add_layers_to_viewer:
            for layer_label in add_layers_to_viewer:
                if hasattr(viewer, 'reference'):
                    self.add_data_to_viewer(viewer.reference, layer_label)

        # Send out a toast message
        self.hub.broadcast(ViewerAddedMessage(vid, sender=self))

        return viewer

    def load_configuration(self, path=None, config=None):
        """
        Parses the provided input into a configuration
        dictionary and populates the appropriate state values
        with the results.  Provided input can either be a
        configuration YAML file or a pre-made configuration
        dictionary.

        Parameters
        ----------
        path : str, optional
            Path to the configuration file to be loaded. In the case where this
            is ``None``, it loads the default configuration. Optionally, this
            can be provided as name reference. **NOTE** This optional way to
            define the configuration will be removed in future versions.
        config : dict, optional
            A dictionary of configuration settings to be loaded.  The dictionary
            contents should be the same as a YAML config file specification.
        """
        # reset the application state
        self._reset_state()

        # load the configuration from the yaml file or configuration object
        assert not (path and config), 'Cannot specify both a path and a config object!'
        if config:
            assert isinstance(config, dict), 'configuration object must be a dictionary'
        else:
            # check if the input path is actually a dict object
            if isinstance(path, dict):
                config = path
            else:
                config = read_configuration(path=path)

        # store the loaded config object
        self._loaded_configuration = config
        # give the vue templates access to the current config/layout
        self.config = config['settings'].get('configuration', 'unknown').lower()
        self.vdocs = 'latest' if 'dev' in __version__ else 'v'+__version__
        if self.config in ALL_JDAVIZ_CONFIGS:
            self.docs_link = f'https://jdaviz.readthedocs.io/en/{self.vdocs}/{self.config}/index.html'  # noqa
        else:
            self.docs_link = f'https://jdaviz.readthedocs.io/en/{self.vdocs}'

        self.state.settings.update(config.get('settings'))

        viewer_items = []

        def compose_viewer_area(viewer_area_items):
            layout_items = []

            for item in viewer_area_items:
                viewer_ids = []

                for view in item.get('viewers', []):
                    viewer = self._application_handler.new_data_viewer(
                        viewer_registry.members.get(view['plot'])['cls'],
                        data=None, show=False)
                    if viewer.figure_widget.layout is None:
                        viewer.figure_widget.layout = Layout()
                    viewer.figure_widget.layout.height = '100%'

                    viewer_item = self._create_viewer_item(
                        name=view.get('name'),
                        viewer=viewer,
                        reference=view.get('reference'))

                    self._viewer_store[viewer_item['id']] = viewer
                    viewer_items.append(viewer_item)
                    viewer_ids.append(viewer_item['id'])

                children = compose_viewer_area(item.get('children', []))
                if item['container'] == 'stack' and not children:
                    layout_items.append({'type': 'stack', 'viewers': viewer_ids})
                else:
                    # The existing configuration renders structural children before
                    # its own viewers, but creates parent viewers first (above).
                    children.extend({'type': 'stack', 'viewers': [vid]} for vid in viewer_ids)
                    layout_items.append({'type': SPLIT_TYPES[item['container']],
                                         'children': children})

            return layout_items

        if config.get('viewer_area') is not None:
            root = {'type': 'row', 'children': compose_viewer_area(config['viewer_area'])}
            with delay_callback(self.state, 'viewer_items', 'viewer_layout'):
                self.state.viewer_items = [*self.state.viewer_items, *viewer_items]
                self.state.viewer_layout = validate_and_normalize(
                    {'version': 1, 'root': root},
                    viewer_ids=[item['id'] for item in self.state.viewer_items])

        # Add the toolbar item filter to the toolbar component
        for name in config.get('toolbar', []):
            tool = tool_registry.members.get(name)(app=self)

            self.state.tool_items.append({
                'name': name,
                'widget': "IPY_MODEL_" + tool.model_id
            })

            self._application_handler._tools[name] = tool

        # Loaders
        def open():
            self.state.drawer_content = 'loaders'  # TODO: rename to "add"?
            self.state.add_subtab = 0

        def close():
            self.state.loader_selected = ''

        def set_active_loader(resolver):
            self.state.loader_selected = resolver

        # registry will be populated at import
        if self.config != 'mosviz':
            import jdaviz.core.loaders  # noqa
            # Determine which loaders to disable
            disabled_loaders = self.state.settings.get('disabled_loaders')
            if disabled_loaders is None:
                # Default: disable loaders based on server_is_remote setting
                if self.state.settings.get('server_is_remote', False):
                    disabled_loaders = ['file', 'file drop', 'url', 'object',
                                        'astroquery', 'virtual observatory']
                else:
                    disabled_loaders = []
            for name, Resolver in loader_resolver_registry.members.items():
                if name in disabled_loaders:
                    continue
                loader = Resolver(app=self,
                                  open_callback=open,
                                  close_callback=close,
                                  set_active_loader_callback=set_active_loader)
                self.state.loader_items.append({
                    'name': name,
                    'label': name,
                    'requires_api_support': loader.requires_api_support,
                    'required_dev_flags': list(Resolver.required_dev_flags),
                    'widget': "IPY_MODEL_" + loader.model_id,
                    'api_methods': loader.api_methods,
                })
            # initialize selection (tab) to first entry
            if len(self.state.loader_items):
                self.state.loader_selected = self.state.loader_items[0]['name']

        # Tray plugins
        if self.config == 'deconfigged':
            self.update_tray_items_from_registry()
        else:
            for name in config.get('tray', []):
                tray_registry_member = tray_registry.members.get(name)
                self.state.tray_items.append(self._create_tray_item(tray_registry_member))

        # Viewer creators — populate for deconfigged and any downstream config
        if self.config not in ('imviz', 'mosviz', 'specviz', 'specviz2d', 'cubeviz', 'rampviz'):
            import jdaviz.core.viewer_creators  # noqa
            self.update_new_viewers_from_registry()

    def update_loaders_from_registry(self):
        if self.config in ('imviz', 'mosviz', 'specviz', 'specviz2d', 'cubeviz', 'rampviz'):
            raise NotImplementedError("update_loaders_from_registry is only "
                                      "implemented for the deconfigged app")
        for loader in self._jdaviz_helper.loaders.values():
            loader.format._update_items()

    def _add_custom_loader(self, resolver, input, name, open_in_tray=False, load=False,
                           format=None):
        """
        Private method to programmatically add a custom loader with preset input.

        This creates a loader entry that appears in the source dropdown but doesn't
        show the input UI (similar to server_is_remote behavior).

        Parameters
        ----------
        resolver : str
            Resolver type ('file', 'object', or 'url').
        input : str or object
            Input for the resolver. For 'file', an absolute path to the file.
            For 'object', any Python object. For 'url', a URL string.
        name : str
            Name for this loader.
        open_in_tray : bool, optional
            Whether to set this as the selected loader in the tray.
        load : bool, optional
            Whether to immediately load the data after adding the loader.
        format : str or list of str, optional
            If provided, restrict the format dropdown to only include the specified
            format(s). Other formats will not be attempted or shown.

        Returns
        -------
        loader
            The new loader user API object.
        """
        # Map resolver names to preset classes
        preset_resolver_map = {
            'file': PresetFileResolver,
            'object': PresetObjectResolver,
            'url': PresetURLResolver
        }

        if resolver not in preset_resolver_map:
            raise ValueError(f"Unknown resolver type '{resolver}'. "
                             f"Must be one of: {', '.join(preset_resolver_map.keys())}")

        PresetResolverClass = preset_resolver_map[resolver]

        # Ensure unique name
        existing_names = [item['name'] for item in self.state.loader_items]
        if name in existing_names:
            raise ValueError(f"Loader name must be unique. A loader with the name '{name}' already exists.")  # noqa

        # Define callbacks (same as in initialization)
        def open():
            self.state.drawer_content = 'loaders'
            self.state.add_subtab = 0

        def close():
            self.state.loader_selected = ''

        def set_active_loader(res):
            self.state.loader_selected = res

        # Create the preset resolver instance
        loader = PresetResolverClass(
            input,
            title=name,
            app=self,
            open_callback=open,
            close_callback=close,
            set_active_loader_callback=set_active_loader,
            format=format
        )

        # Set the registry label to match the name for open_in_tray to work
        loader._registry_label = name

        # Add to loader_items
        self.state.loader_items.append({
            'name': name,
            'label': name,
            'requires_api_support': loader.requires_api_support,
            'required_dev_flags': list(PresetResolverClass.required_dev_flags),
            'widget': "IPY_MODEL_" + loader.model_id,
            'api_methods': loader.api_methods,
        })

        ldr = self._jdaviz_helper.loaders[name]
        if open_in_tray:
            ldr.open_in_tray()
        if load:
            ldr.load()

        return ldr

    def update_tray_items_from_registry(self):
        if self.config in ('imviz', 'mosviz', 'specviz', 'specviz2d', 'cubeviz', 'rampviz'):
            raise NotImplementedError("update_tray_items_from_registry is only "
                                      "implemented for the deconfigged app")
        # need to rebuild in order, just pulling from existing dict if its already there
        tray_items = []
        for category in ['app:options', 'data:reduction',
                         'data:manipulation', 'data:analysis',
                         'core']:
            for tray_registry_member in tray_registry.members_in_category(category):
                if not tray_registry_member.get('overwrite', False):
                    try:
                        tray_item = self.get_tray_item_from_name(
                            tray_registry_member.get('name'), return_widget=False)
                    except KeyError:
                        create_new = True
                    else:
                        create_new = False
                else:
                    create_new = True

                if create_new:
                    try:
                        tray_item = self._create_tray_item(tray_registry_member)
                    except Exception as e:
                        self.hub.broadcast(SnackbarMessage(
                            f"Failed to load plugin {tray_registry_member.get('name')}: {e}",
                            sender=self, color='error', traceback=e))
                tray_items.append(tray_item)

        self.state.tray_items = tray_items

    def _create_tray_item(self, tray_registry_member):
        tray_item_instance = tray_registry_member.get('cls')(app=self, tray_instance=True)

        # store a copy of the tray name in the instance so it can be accessed by the
        # plugin itself
        tray_item_label = tray_registry_member.get('label')

        tray_item_description = tray_item_instance.plugin_description
        # NOTE: is_relevant is later updated by observing irrelvant_msg traitlet
        tray_item = {
            'name': tray_registry_member.get('name'),
            'label': tray_item_label,
            'sidebar': tray_item_instance._sidebar,
            'subtab': tray_item_instance._subtab,
            'tray_item_description': tray_item_description,
            'api_methods': tray_item_instance.api_methods,
            'is_relevant': len(tray_item_instance.irrelevant_msg) == 0,
            'widget': "IPY_MODEL_" + tray_item_instance.model_id
        }
        return tray_item

    def update_new_viewers_from_registry(self):
        if self.config in ('imviz', 'mosviz', 'specviz', 'specviz2d', 'cubeviz', 'rampviz'):
            raise NotImplementedError("update_new_viewers_from_registry is only "
                                      "implemented for the deconfigged app")

        # need to rebuild in order, just pulling from existing dict if its already there
        new_viewer_items = []
        for name, vc_registry_member in viewer_creator_registry.members.items():
            try:
                item = self.get_new_viewer_item_from_name(
                            name, return_widget=False)
            except KeyError:
                try:
                    item = self._create_new_viewer_item(vc_registry_member)
                except Exception as e:
                    self.hub.broadcast(SnackbarMessage(
                        f"Failed to load viewer {name}: {e}",
                        sender=self, color='error', traceback=e))
                    continue

            new_viewer_items.append(item)

        self.state.new_viewer_items = new_viewer_items
        relevant_items = [nvi for nvi in new_viewer_items if nvi['is_relevant']]
        if not len(self.state.new_viewer_selected) and len(relevant_items):
            self.state.new_viewer_selected = relevant_items[0]['label']

    def _create_new_viewer_item(self, vc_registry_member):
        def open():
            self.state.drawer_content = 'loaders'  # TODO: rename to "add"?
            self.state.add_subtab = 1

        def close():
            self.state.new_viewer_selected = ''

        def set_active_viewer_creator(new_viewer_label):
            self.state.new_viewer_selected = new_viewer_label

        vc_instance = vc_registry_member(app=self,
                                         open_callback=open,
                                         close_callback=close,
                                         set_active_callback=set_active_viewer_creator)
        new_viewer_item = {
            'label': vc_registry_member._registry_label,
            'widget': "IPY_MODEL_" + vc_instance.model_id,
            'api_methods': vc_instance.api_methods,
            'is_relevant': vc_instance.is_relevant,
        }
        return new_viewer_item

    def get_new_viewer_item_from_name(self, name, return_widget=True):
        return self._get_state_item_from_name(self.state.new_viewer_items,
                                              name, return_widget)

    def _autoconnect_state(self):
        # Create bidirectional connections between all CallbackProperty
        # attributes on self.state (the ApplicationState) and traitlets on
        # this widget, so that changes to e.g. self.state.drawer_content
        # automatically sync to Vue and vice versa. Property types are
        # inferred from the descriptors (ListCallbackProperty -> list,
        # DictCallbackProperty -> dict, etc.). Non-CallbackProperty
        # attributes like snackbar_queue are ignored automatically.
        autoconnect_callbacks_to_vue(self.state, self,
                                     infer_properties_from='python',
                                     prefix='state_')

    def _reset_state(self):
        """ Resets the application state """
        self.state = ApplicationState()
        self._autoconnect_state()
        self._application_handler._tools = {}

    def get_configuration(self, path=None, section=None):
        """Returns a copy of the application configuration.

        Returns a copy of the configuration specification. If path
        is not specified, returns the currently loaded configuration.

        Parameters
        ----------
        path : str, optional
            path to the configuration file to be retrieved.
        section : str, optional
            A section of the configuration to retrieve.

        Returns
        -------
        cfg : dict
            A configuration specification dictionary.

        """

        config = None
        if not path:
            config = self._loaded_configuration

        cfg = get_configuration(path=path, section=section, config=config)
        return cfg

    def _get_state_item_from_name(self, state_list, name, return_widget=True):
        from ipywidgets.widgets import widget_serialization

        ret_item = None
        for item in state_list:
            if item.get('name') == name or item.get('label') == name:
                ipy_model_id = item['widget']
                if return_widget:
                    ret_item = widget_serialization['from_json'](ipy_model_id, None)
                else:
                    ret_item = item
                break

        if ret_item is None:
            raise KeyError(f'{name} not found')

        return ret_item

    def get_tray_item_from_name(self, name, return_widget=True):
        """Return the instance of a tray item for a given name.
        This is useful for direct programmatic access to Jdaviz plugins
        registered under tray items.

        Parameters
        ----------
        name : str
            The name used when the plugin was registered to
            an internal `~jdaviz.core.registries.TrayRegistry`.

        Returns
        -------
        tray_item : obj
            The instance of the plugin registered to tray items.

        Raises
        ------
        KeyError
            Name not found.
        """
        return self._get_state_item_from_name(self.state.tray_items, name, return_widget)

    def _init_data_associations(self):
        # assume all Data are parents:
        data_associations = {
            data.label: {'parent': None, 'children': []}
            for data in self.data_collection
        }
        return data_associations

    def _add_assoc_data_as_parent(self, data_label):
        self._data_associations[data_label] = {'parent': None, 'children': []}

    def _next_root_layer_icon(self, layer_icons=None, exclude=()):
        """
        Determine the next available root (non-child) layer icon.

        Assigns an icon (A, B, C, ..., AA, AB, ...) to a root (non-parented) data layer.
        The icon follows the highest index currently in use so that removing an entry
        does not cause the icon of a subsequently loaded entry to collide with an existing one.

        E.g., if data A, B, C have layer icons a, b, c and B is removed, the next
        loaded root layer receives icon d (not b).

        Parameters
        ----------
        layer_icons : dict, optional
            Mapping of data label to icon. If None, uses the current ``state.layer_icons``.
        exclude : sequence, optional
            Labels to exclude from consideration

        Returns
        -------
        icon : str
            The next available root layer icon.
        """
        if layer_icons is None:
            layer_icons = self.state.layer_icons
        indices = [alpha_index_to_int(icon) for label, icon in layer_icons.items()
                   if label not in exclude]
        indices = [index for index in indices if index is not None]
        return alpha_index(max(indices) + 1 if len(indices) else 0)

    def _next_child_layer_icon(self, parent_icon, layer_icons=None, exclude=()):
        """
        Determine the next available sublayer icon for a child data layer.

        Assigns an icon (e.g., a1, a2, a3) to a child of the layer
        with the given ``parent_icon``. Similar to root icons, this follows the highest
        index in use so that removing a sublayer does not cause a collision.

        For example, if a parent a has children with icons a1, a2 and
        a1 is removed, the next child receives icon a3 (not a1).

        Parameters
        ----------
        parent_icon : str
            The icon of the parent layer (e.g., a).
        layer_icons : dict, optional
            Mapping of data label to icon. If None, uses the current ``state.layer_icons``.
        exclude : sequence, optional
            Labels to exclude from consideration.

        Returns
        -------
        icon : str
            The next available sublayer icon for the given parent.
        """
        if layer_icons is None:
            layer_icons = self.state.layer_icons
        highest = 0
        for label, icon in layer_icons.items():
            if label in exclude or not icon.startswith(parent_icon):
                continue
            suffix = icon[len(parent_icon):]
            if suffix.isdigit():
                highest = max(highest, int(suffix))
        return f"{parent_icon}{highest + 1}"

    def _remove_assoc_data(self, data_label):
        """
        Remove a data layer from the parent/child association map.

        When a data layer is removed from the app, this method:
        1. Removes it from ``_data_associations`` and ``state.layer_icons``.
        2. Detaches it from its parent (if any).
        3. Promotes its children (if any) to root layers and assigns them new icons
           to reflect their new status.
        4. Updates ``state.data_items`` to clear stale parent/child references.

        This ensures that remaining child layers are no longer displayed as children
        of a non-existent parent, and icon collisions do not occur if data is re-loaded.

        Parameters
        ----------
        data_label : str
            The label of the data layer to remove.
        """
        assoc = self._data_associations.pop(data_label, None)

        # Remove the icon even if there was no association to prevent reusing a stale icon
        layer_icons = {label: icon for label, icon in self.state.layer_icons.items()
                       if label != data_label}
        icons_changed = len(layer_icons) != len(self.state.layer_icons)

        if assoc is None:
            if icons_changed:
                self.state.layer_icons = layer_icons
            return

        data_item = next((di for di in self.state.data_items
                          if di['name'] == data_label), None)
        data_id = data_item['id'] if data_item is not None else None
        if data_item is not None:
            # Clear parent/child references in the state item
            data_item['parent'] = None
            data_item['children'] = []

        # Detach from parent (if it still exists in the data collection)
        parent_label = assoc.get('parent')
        if parent_label in self._data_associations:
            children = self._data_associations[parent_label]['children']
            self._data_associations[parent_label]['children'] = [child for child in children
                                                                 if child != data_label]
            for di in self.state.data_items:
                if di['name'] == parent_label and data_id in di['children']:
                    di['children'] = [child_id for child_id in di['children']
                                      if child_id != data_id]

        # Promote children to root layers and update their icons
        for child_label in assoc.get('children', []):
            if child_label not in self._data_associations:
                continue

            # Update association: child is no longer parented
            self._data_associations[child_label]['parent'] = None
            for di in self.state.data_items:
                if di['name'] == child_label:
                    di['parent'] = None

            # Assign a new icon that reflects the child's new root status
            if child_label in layer_icons:
                layer_icons[child_label] = self._next_root_layer_icon(
                    layer_icons=layer_icons, exclude=[child_label])
                icons_changed = True

        if icons_changed:
            self.state.layer_icons = layer_icons

    def _set_assoc_data_as_child(self, data_label, new_parent_label):
        for data_item in self.state.data_items:
            if data_item['name'] == data_label:
                child_id = data_item['id']
            elif data_item['name'] == new_parent_label:
                new_parent_id = data_item['id']

        # Data has a new parent:
        self._data_associations[data_label]['parent'] = new_parent_label

        # parent has a new child:
        self._data_associations[new_parent_label]['children'].append(data_label)

        # update the data item so vue can see the change:
        for data_item in self.state.data_items:
            if data_item['name'] == data_label:
                data_item['parent'] = new_parent_id
            elif data_item['name'] == new_parent_label:
                data_item['children'].append(child_id)

    def _get_assoc_data_children(self, data_label):
        # intentionally not recursive for now, just one generation:
        return self._data_associations.get(data_label, {}).get('children', [])

    def _get_assoc_data_parent(self, data_label):
        return self._data_associations.get(data_label, {}).get('parent')
