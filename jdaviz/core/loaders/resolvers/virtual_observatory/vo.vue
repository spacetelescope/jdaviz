<template>
  <j-loader
    title="Virtual Observatory"
    :popout_button="popout_button"
    :spinner="spinner"
    :spinner_success_message="spinner_success_message"
    :parsed_input_is_empty="parsed_input_is_empty"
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
    :is_wcs_linked="is_wcs_linked"
    :image_data_loaded="image_data_loaded"
    :footprint_select_icon="footprint_select_icon"
    :custom_toolbar_enabled="custom_toolbar_enabled"
  >
    <v-form v-model="all_fields_filled">

      <plugin-select
        :items="producttype_choices"
        v-model:selected="producttype_selected"
        label="Data Product"
        hint="Type of Data Products to Query"
        api_hint="ldr.producttype ="
        :api_hints_enabled="api_hints_enabled"
        :disabled="false"
      ></plugin-select>

      <j-plugin-section-header>Source Selection</j-plugin-section-header>

      <plugin-select
        :items="search_input_items.map(i => i.label)"
        v-model:selected="search_input_selected"
        label="Input"
        api_hint="ldr.search_input ="
        :api_hints_enabled="api_hints_enabled"
        hint="Select the source of cone-search coordinates."
      ></plugin-select>

      <!-- Source mode -->
      <div v-if="search_input_selected === 'Source'">
        <j-flex-row>
          <v-text-field
            variant="underlined"
            v-model="source"
            :label="api_hints_enabled ? 'ldr.source =' : 'Source/Coordinates'"
            :class="api_hints_enabled ? 'api-hint' : null"
            hint="Enter a source name or coordinate pair in degrees to center your query on."
            :rules="[() => !!source || 'This field is required']"
            persistent-hint>
          </v-text-field>
        </j-flex-row>
      </div>

      <!-- Viewer mode -->
      <div v-if="search_input_selected === 'Viewer'">
        <plugin-viewer-select
          :items="viewer_items"
          v-model:selected="viewer_selected"
          :show_if_single_entry="false"
          label="Viewer"
          api_hint="ldr.viewer ="
          :api_hints_enabled="api_hints_enabled"
          hint="Select a viewer to retrieve center coordinates."
        />

        <div style="display: flex; flex-direction: column; gap: 2px; padding-top: 4px; padding-bottom: 4px">
          <div style="display: grid; grid-template-columns: auto 1fr; align-items: center; column-gap: 8px">
            <v-switch
              v-model="coord_follow_viewer_pan"
              color="primary"
              hide-details
              density="compact"
            ></v-switch>
            <span style="font-size: 1rem; font-weight: 500; padding-left: 8px">Follow Viewer Center</span>
            <div></div>
            <span v-if="viewer_centered && viewer_center_value" class="text-medium-emphasis" style="font-size: 0.875rem; margin-top: -6px; padding-left: 8px">{{ viewer_center_value }}</span>
            <span v-else-if="source" class="text-medium-emphasis" style="font-size: 0.875rem; margin-top: -6px; padding-left: 8px">{{ source }}</span>
          </div>
          <div class="text-medium-emphasis" style="font-size: 0.75rem; margin-top: 2px">
            Automatically adjust coordinates as viewer pans and zooms.
          </div>
        </div>

        <div style="display: flex; flex-direction: column; gap: 2px; padding-top: 4px; padding-bottom: 4px">
          <div style="display: grid; grid-template-columns: auto 1fr; align-items: center; column-gap: 8px">
            <v-switch
              v-model="radius_sync_with_viewer_fov"
              color="primary"
              hide-details
              density="compact"
            ></v-switch>
            <span style="font-size: 1rem; font-weight: 500; padding-left: 8px">Sync Radius with FOV</span>
            <div></div>
            <span class="text-medium-emphasis" style="font-size: 0.875rem; margin-top: -6px; padding-left: 8px">{{ viewer_fov_radius_value }}</span>
          </div>
          <div class="text-medium-emphasis" style="font-size: 0.75rem; margin-top: 2px; margin-bottom: 10px">
            Sync the query radius with the viewer's field of view.
          </div>
        </div>
      </div>

      <!-- Metadata mode -->
      <div v-if="search_input_selected === 'Metadata'">
        <plugin-select
          :items="data_items"
          v-model:selected="data_selected"
          :show_if_single_entry="false"
          label="Data"
          api_hint="ldr.dataset ="
          :api_hints_enabled="api_hints_enabled"
          hint="Select a dataset to retrieve target coordinates from metadata."
        />
        <plugin-dataset-select
          :items="dataset_items"
          v-model:selected="dataset_selected"
          :show_if_single_entry="['mosviz', 'cubeviz'].indexOf(config) !== -1"
          label="Data"
          api_hint='ldr.dataset ='
          :api_hints_enabled="api_hints_enabled"
          hint="Select the data from which to retrieve target coordinates."
        />
        <j-flex-row>
          <v-col>
            <plugin-select
              :items="potential_ra_keys.map(i => i.label)"
              v-model:selected="ra_key_selected"
              :show_if_single_entry="false"
              label="RA key"
              hint="Select metadata key to use for RA"
              api_hint='ldr.ra_key ='
              :api_hints_enabled="api_hints_enabled"
            ></plugin-select>
          </v-col>
          <v-col>
            <plugin-select
              :items="potential_dec_keys.map(i => i.label)"
              v-model:selected="dec_key_selected"
              :show_if_single_entry="false"
              label="Dec key"
              hint="Select metadata key to use for Dec"
              api_hint='ldr.dec_key ='
              :api_hints_enabled="api_hints_enabled"
            ></plugin-select>
          </v-col>
        </j-flex-row>
        <j-flex-row class="justify-left" style="margin-top: -24px">
          <v-col cols="6">
            <span class="text-medium-emphasis" style="font-size: 0.875rem;">{{ source.split(' ')[0] }}</span>
          </v-col>
          <v-col cols="6">
            <span class="text-medium-emphasis" style="font-size: 0.875rem;">{{ source.split(' ')[1] }}</span>
          </v-col>
        </j-flex-row>
      </div>

      <!-- Catalog mode -->
      <div v-if="search_input_selected === 'Catalog'">
        <plugin-dataset-select
          :items="catalog_items"
          v-model:selected="catalog_selected"
          label="Catalog"
          :show_if_single_entry="true"
          api_hint="ldr.catalog ="
          :api_hints_enabled="api_hints_enabled"
          hint="Select a loaded catalog. The resource is queried once per catalog row."
        />

        <plugin-select
          :items="catalog_subset_items.map(i => i.label)"
          v-model:selected="catalog_subset_selected"
          label="Subset"
          api_hint="ldr.catalog_subset ="
          :api_hints_enabled="api_hints_enabled"
          hint="Optionally restrict the query to a subset of catalog rows."
        ></plugin-select>

        <j-flex-row>
          <v-radio-group
            v-model="catalog_col_type"
            row
            label="Coordinates from"
            style="margin-top: 15px"
          >
            <v-radio
                label="RA/Dec Columns"
                value="sky_coords"
                style="margin-top: -8px"
            ></v-radio>
            <v-radio
              label="Source Names"
              value="source_name"
              :disabled="catalog_name_col_items.length === 0"
              style="margin-top: -8px"
            ></v-radio>
          </v-radio-group>
        </j-flex-row>
        <v-alert
          v-if="catalog_name_col_items.length === 0"
          type="info"
          dense
          style="margin-top: -20px; margin-bottom: 8px"
        >
          No source name columns found.
        </v-alert>

        <plugin-select
          v-if="catalog_col_type === 'source_name'"
          :items="catalog_name_col_items.map(i => i.label)"
          v-model:selected="catalog_name_col_selected"
          label="Source Name Column"
          api_hint="ldr.catalog_name_col ="
          :api_hints_enabled="api_hints_enabled"
          hint="Column of source names to resolve into coordinates."
        ></plugin-select>

        <j-flex-row v-if="catalog_col_type === 'source_name'">
          <v-alert type="warning" dense>
            Source-name resolution issues one request per catalog row (Sesame/CDS).
            Large catalogs may take significant time.
          </v-alert>
        </j-flex-row>
      </div>

      <div>
        <plugin-select
          :items="coordframe_choices.map(i => i.label)"
          v-model:selected="coordframe_selected"
          label="Coordinate Frame"
          api_hint="ldr.coordframe ="
          :api_hints_enabled="api_hints_enabled"
          hint="Astronomical Coordinate Frame of the provided Coordinates."
        ></plugin-select>
      </div>

      <j-flex-row justify="space-between">
        <div :style="{ width: '55%' }">
          <v-text-field
            variant="underlined"
            v-model.number="radius"
            type="number"
            :disabled="search_input_selected === 'Viewer' && radius_sync_with_viewer_fov"
            :label="api_hints_enabled ? 'ldr.radius =' : 'Radius'"
            :class="api_hints_enabled ? 'api-hint' : null">
          </v-text-field>
        </div>
        <div :style="{ width: '40%' }">
          <plugin-select
            :items="radius_unit_items.map(i => i.label)"
            v-model:selected="radius_unit_selected"
            label="Unit"
            api_hint="ldr.radius_unit ="
            :api_hints_enabled="api_hints_enabled"
          ></plugin-select>
        </div>
      </j-flex-row>
      <j-flex-row>
        <span class="v-messages" style="width: 100%; padding: 0 12px; margin-top: -12px">
          Angular radius around source coordinates, within which to query for data.
        </span>
      </j-flex-row>

      <j-plugin-section-header>Survey Collections</j-plugin-section-header>
      <j-flex-row>
        <j-tooltip tipid='plugin-vo-filter-coverage'>
          <plugin-switch
            v-model:value="resource_filter_coverage"
            label="Filter by Coverage"
            api_hint="ldr.resource_filter_coverage ="
            :api_hints_enabled="api_hints_enabled"
          ></plugin-switch>
        </j-tooltip>
      </j-flex-row>

      <plugin-select
        :show_if_single_entry="true"
        :items="waveband_items.map(i => i.label)"
        v-model:selected="waveband_selected"
        label="Resource Waveband"
        :search="true"
        api_hint="ldr.waveband ="
        :api_hints_enabled="api_hints_enabled"
        hint="Select a spectral waveband to filter your surveys"
      ></plugin-select>


      <plugin-select
        :show_if_single_entry="true"
        :items="resource_items.map(i => i.label)"
        v-model:selected="resource_selected"
        :loading="resources_loading"
        :rules="[() => !!resource_selected || 'This field is required']"
        label="Available Resources"
        :search="true"
        api_hint="ldr.resource ="
        :api_hints_enabled="api_hints_enabled"
        hint="Select a resource to query"
      ></plugin-select>

      <j-flex-row justify="space-between" style="margin-top: 12px">
        <v-text-field
          variant="underlined"
          v-model.number='max_results'
          type="number"
          style="padding: 0px"
          :label="api_hints_enabled ? 'ldr.max_results =' : 'Max Results'"
          :class="api_hints_enabled ? 'api-hint' : null"
          persistent-hint
          hint="Maximum number of results to return from the query."
        ></v-text-field>
      </j-flex-row>
    </v-form>

    <j-flex-row class="row-no-outside-padding" justify="end">
      <span v-if="query_progress" style="align-self: center; margin-right: 8px; font-size: 0.85em; color: gray;">
        {{ query_progress }}
      </span>
      <plugin-action-button
        :spinner="results_loading"
        :disabled="!all_fields_filled"
        :results_isolated_to_plugin="true"
        :api_hints_enabled="api_hints_enabled"
        @click="query_archive">
          {{ api_hints_enabled ?
              'ldr.query_archive()'
              :
              'Query Archive'
          }}
      </plugin-action-button>
    </j-flex-row>

    <j-loader-banner-messages :items="loader_message_items"></j-loader-banner-messages>
  </j-loader>
</template>

<script>
export default {
  data() {
    return {
      all_fields_filled: false, // Reactive property for form validity
    };
  },
};
</script>
