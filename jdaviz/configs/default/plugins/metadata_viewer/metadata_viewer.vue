<template>
  <j-tray-plugin
    :copy_api_icon="copy_api_icon"
    :config="config"
    plugin_key="Metadata"
    v-model:api_hints_enabled="api_hints_enabled"
    :description="docs_description"
    :link="docs_link || 'https://jdaviz.readthedocs.io/en/'+vdocs+'/'+config+'/plugins.html#metadata-viewer'"
    :popout_button="popout_button"
    v-model:scroll_to="scroll_to">

    <!-- for specviz, we'll allow this to hide for a single entry, but since filters are being
         applied on other configs, we'll always show -->
    <plugin-dataset-select
      :items="dataset_items"
      v-model:selected="dataset_selected"
      :show_if_single_entry="config!='specviz'"
      label="Data"
      api_hint='plg.dataset ='
      :api_hints_enabled="api_hints_enabled"
      hint="Select the data to see metadata."
    />

    <j-flex-row v-if="has_primary || api_hints_enabled">
      <plugin-switch
        v-model:value="show_primary"
        label='Show primary header'
        api_hint='plg.show_primary = '
        :api_hints_enabled="api_hints_enabled"
        hint="Show MEF primary header metadata instead."
      />
    </j-flex-row>

    <j-plugin-section-header>Metadata</j-plugin-section-header>
    <div v-if="has_metadata">
      <j-flex-row v-if="api_hints_enabled">
        <span class="api-hint">
          plg.metadata
        </span>
      </j-flex-row>
      <j-flex-row>
        <v-text-field
          variant="underlined"
          v-model='metadata_filter'
          append-icon='mdi-magnify'
          style="padding: 0px 8px"
          clearable
          hide-details
        ></v-text-field>
      </j-flex-row>
      <v-row class="vuetify2"
        v-for="item in metadata.filter((item) => {return metadata_filter === null || item.join().toLowerCase().indexOf(metadata_filter.toLowerCase()) !== -1})"
        :key="item[0]"
        no-gutters>
        <v-col cols=12><B>{{ item[0] }}</B> | {{ item[1] }}</v-col>
        <v-col v-if="has_comments" cols=12 class="text--secondary">{{ item[2] }}</v-col>
      </v-row>
    </div>
    <j-flex-row v-else>
      <span class="v-messages v-messages__message text--secondary">
          Selected data does not contain any metadata.
      </span>
    </j-flex-row>

  </j-tray-plugin>
</template>
