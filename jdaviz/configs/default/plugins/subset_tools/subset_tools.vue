<template>
  <j-tray-plugin
    :copy_api_icon="copy_api_icon"
    :config="config"
    plugin_key="Subset Tools"
    v-model:api_hints_enabled="api_hints_enabled"
    :description="docs_description"
    :link="docs_link || 'https://jdaviz.readthedocs.io/en/'+vdocs+'/'+config+'/plugins.html#subset-tools'"
    :popout_button="popout_button"
    v-model:scroll_to="scroll_to">

    <plugin-loaders-panel
      v-if="!server_is_remote"
      v-model:loader_panel_ind="loader_panel_ind"
      :loader_items="loader_items"
      v-model:loader_selected="loader_selected"
      :api_hints_enabled="api_hints_enabled"
      :api_hints_obj="api_hints_obj"
      style="margin-bottom: 24px"
    ></plugin-loaders-panel>

    <j-flex-row v-if="api_hints_enabled && config === 'imviz'">
      <j-api-hint>plg.subset.multiselect = {{ boolToString(multiselect) }}</j-api-hint>
    </j-flex-row>
    <j-flex-row v-if="config === 'imviz'">
      <div style="width: calc(100% - 32px)">
      </div>
      <div style="width: 32px">
        <j-tooltip tooltipcontent="Multiselect for recentering subsets">
          <v-btn
            variant="text"
            style="opacity: 0.7"
            @click="() => {multiselect = !multiselect}"
          >
            <img :src="multiselect ? icon_checktoradial : icon_radialtocheck" width="24" class="invert-if-dark"/>
          </v-btn>
        </j-tooltip>
      </div>
    </j-flex-row>

    <v-row class="vuetify2" align=center>
      <v-col cols=10 justify="left">
        <plugin-subset-select
          :items="subset_items"
          v-model:selected="subset_selected"
          :multiselect="multiselect"
          :show_if_single_entry="true"
          v-model:mode="subset_select_mode"
          v-model:edit_value="subset_edit_value"
          :rename_error_message="rename_error_message"
          label="Subset"
          api_hint="plg.subset ="
          api_hint_rename="plg.rename_subset"
          api_hint_remove="plg.delete_subset"
          :api_hints_enabled="api_hints_enabled"
          hint="Select subset to edit."
        />
      </v-col>
      <v-col justify="center" cols=2>
        <j-tooltip tipid='g-subset-mode'>
          <g-subset-mode></g-subset-mode>
        </j-tooltip>
      </v-col>
    </v-row>

    <j-flex-row v-if="api_hints_enabled" style="margin-top: -12px">
      <j-api-hint>plg.combination_mode = '{{ combination_mode_selected }}'</j-api-hint>
    </j-flex-row>

    <!-- Sub-plugin for recentering of spatial subset (Imviz only) -->
    <j-flex-row v-if="(config=='imviz' || config=='deconfigged') && is_centerable && recenter_dataset_items.length > 0"
                style="padding-top: 16px">
      <v-expansion-panels accordion v-model="subplugins_opened">
        <v-expansion-panel>
          <v-expansion-panel-title >
            <span style="padding: 6px">Recenter</span>
          </v-expansion-panel-title>
          <v-expansion-panel-text class="plugin-expansion-panel-content">
            <plugin-dataset-select
             :items="recenter_dataset_items"
             v-model:selected="recenter_dataset_selected"
             :show_if_single_entry="true"
             label="Data"
             api_hint="plg.recenter_dataset ="
             :api_hints_enabled="api_hints_enabled"
             hint="Select the data for centroiding."
            />
            <j-flex-row justify="end" no-gutters>
              <j-tooltip tooltipcontent="Recenter subset to centroid of selected data">
                <v-btn
                  color="primary"
                  variant="text"
                  @click="recenter_subset"
                  :class="api_hints_enabled ? 'api-hint' : null"
                >
                  <j-api-hint v-if="api_hints_enabled">plg.recenter()</j-api-hint>
                  <template v-else>Recenter</template>
                </v-btn>
              </j-tooltip>
            </j-flex-row>
          </v-expansion-panel-text>
        </v-expansion-panel>
      </v-expansion-panels>
    </j-flex-row>

    <!-- Show all subregions of a subset, including Glue state and subset type. -->
    <div v-for="(region, index) in subset_definitions" style="padding-top: 16px">
      <j-plugin-section-header style="margin: 0px; margin-left: -12px; text-align: left; font-size: larger; font-weight: bold">
       Subregion {{ index }}</j-plugin-section-header>
      <j-flex-row class="row-no-outside-padding">
        <div style="margin-top: 4px">
            {{ subset_types[index] }} applied with
        </div>
        <div style="margin-top: -2px; padding-bottom: 8px">
            <div v-if="index === 0">
              <img :src="icon_replace" width="20"/>
              replace mode
            </div>
            <div v-else-if="glue_state_types[index] === 'AndState'">
              <img :src="icon_and" width="20"/>
              and mode
            </div>
            <div v-else-if="glue_state_types[index] === 'OrState'">
              <img :src="icon_or" width="20"/>
              add mode
            </div>
            <div v-else-if="glue_state_types[index] === 'AndNotState'">
              <img :src="icon_andnot" width="20"/>
              remove mode
            </div>
            <div v-else-if="glue_state_types[index] === 'XorState'">
              <img :src="icon_xor" width="20"/>
              xor mode
            </div>
        </div>
      </j-flex-row>

      <div v-for="(item, index2) in region">
        <j-flex-row v-if="item.name === 'Parent' || item.name === 'Masked values'" class="row-no-outside-padding">
          <v-text-field
            variant="underlined"
            :label="item.name"
            :model-value="item.value"
            style="padding-top: 0px; margin-top: 0px; margin-bottom: 10px;"
            :readonly="true"
            :hint="item.name === 'Parent' ? 'Subset was defined with respect to this reference data (read-only)' : 'Number of elements included by mask'"
            persistent-hint
          ></v-text-field>
        </j-flex-row>
        <j-flex-row v-else-if="item.name === 'Selected rows'" class="row-no-outside-padding">
          <div style="white-space: pre-line;">
            {{ item.value }}
          </div>
        </j-flex-row>
        <j-flex-row v-else class="row-no-outside-padding">
          <v-text-field
            variant="underlined"
            :label="api_hints_enabled ? 'plg.update_subset(\'' + subset_selected + '\', subregion=' + index + ', ' + item.att + '=' + item.value + ')' : item.name"
            v-model.number="item.value"
            type="number"
            @keyup.enter="update_subset"
            style="padding-top: 0px; margin-top: 0px; margin-bottom: 10px;"
            :suffix="item.unit ? item.unit.replace('Angstrom', 'A') : ''"
            :class="api_hints_enabled ? 'api-hint' : null"
            persistent-hint
          ></v-text-field>
        </j-flex-row>
      </div>
    </div>

      <j-flex-row v-if="!multiselect" justify="end" no-gutters>
        <!-- NOTE: can_freeze is only currently true if lcviz is imported -->
        <j-tooltip v-if="can_freeze" tooltipcontent="Freeze subset to a mask on the underlying data entries">
          <plugin-action-button
            :disabled="subset_selected === 'Create New' || subset_types.includes('Mask')"
            :results_isolated_to_plugin="false"
            @click="freeze_subset"
          >
              Freeze
          </plugin-action-button>
        </j-tooltip>
        <j-tooltip tooltipcontent="Convert composite subset to use only add mode to connect subregions">
          <plugin-action-button
            :disabled="!can_simplify"
            :results_isolated_to_plugin="false"
            :api_hints_enabled="api_hints_enabled"
            @click="simplify_subset"
          >
            {{ api_hints_enabled ?
              'plg.simplify_subset()'
              :
              'Simplify'
            }}
          </plugin-action-button>
        </j-tooltip>
        <plugin-action-button
          :disabled="subset_selected === 'Create New' || subset_types.includes('Table Selection') || subset_types.includes('Mask')"
          :results_isolated_to_plugin="false"
          @click="update_subset"
        >
          Update
        </plugin-action-button>
      </j-flex-row>
      <j-flex-row v-if="api_hints_enabled" justify="end" no-gutters>
        <v-alert type="info" density="compact">
          see individual commands above to update subset properties
        </v-alert>
      </j-flex-row>
  </j-tray-plugin>
</template>

<script>
export default {
  methods: {
    boolToString(b) {
      if (b) {
        return 'True'
      } else {
        return 'False'
      }
    },
  }
}
</script>
