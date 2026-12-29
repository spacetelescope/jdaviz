<template>
  <j-loader
    :title="title"
    :link="'https://jdaviz.readthedocs.io/en/'+vdocs+'/loaders/sources/object.html'"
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
    :server_is_remote="server_is_remote"
    :hide_resolver="hide_resolver"
    :hide_resolver_inputs="hide_resolver_inputs"
    :is_wcs_linked="is_wcs_linked"
    :footprint_select_icon="footprint_select_icon"
    :custom_toolbar_enabled="custom_toolbar_enabled"
    :image_data_loaded="image_data_loaded"
    @link-by-wcs="link_by_wcs"
    @toggle-custom-toolbar="toggle_custom_toolbar"
  >
    <div v-if="!hide_resolver_inputs">
      <v-alert type="info">
        Access the user API in a notebook cell to import a python object.
      </v-alert>
      <v-text-field
        variant="underlined"
        v-model='object_repr'
        prepend-icon='mdi-language-python'
        style="padding: 0px 8px"
        :disabled="true"
        label="ldr.object ="
        class="api-hint"
        :error-messages="parsed_input_not_resolvable_message ? [parsed_input_not_resolvable_message] : []"
      ></v-text-field>
    </div>
  </j-loader>
</template>