<template>
  <j-loader
    :title="title"
    :link="'https://jdaviz.readthedocs.io/en/'+vdocs+'/loaders/sources/file.html'"
    :popout_button="popout_button"
    :spinner="spinner"
    :spinner_success_message="spinner_success_message"
    :parsed_input_is_empty="parsed_input_is_empty"
    :parsed_input_not_resolvable_message="parsed_input_not_resolvable_message"
    :parsed_input_is_query="parsed_input_is_query"
    v-model:treat_table_as_query="treat_table_as_query"
    :observation_table="observation_table"
    :observation_table_populated="observation_table_populated"
    :file_table="file_table"
    :file_table_populated="file_table_populated"
    :file_cache="file_cache"
    :file_timeout="file_timeout"
    :format_items="format_items"
    v-model:format_selected="format_selected"
    :importer_widget="importer_widget"
    :api_hints_enabled="api_hints_enabled"
    :valid_import_formats="valid_import_formats"
    :server_is_remote="server_is_remote"
    :hide_resolver="hide_resolver"
    :hide_resolver_inputs="hide_resolver_inputs"
    :is_wcs_linked="is_wcs_linked"
    :image_data_loaded="image_data_loaded"
    :footprint_select_icon="footprint_select_icon"
    :custom_toolbar_enabled="custom_toolbar_enabled"
  >
    <j-flex-row v-if="!server_is_remote && !hide_resolver_inputs" style="padding-left: 12px; margin-bottom: 16px">
      Select a file with data you want to load into this instance of Jdaviz.
    </j-flex-row>
    <j-flex-row v-if="api_hints_enabled">
      <j-api-hint>ldr.filepath = '{{ filepath }}'</j-api-hint>
    </j-flex-row>
    <jupyter-widget
      v-if="file_chooser_widget && !server_is_remote && !hide_resolver_inputs"
      class="jdaviz-file-browser"
      :widget="file_chooser_widget"
      :key="file_chooser_widget"
    ></jupyter-widget>
  </j-loader>
</template>

<style>
.v-theme--dark .jdaviz-file-browser .solara-file-list-selected {
  background-color: rgba(var(--v-theme-primary), 0.24) !important;
  box-shadow: inset 3px 0 rgb(var(--v-theme-primary));
}
</style>
