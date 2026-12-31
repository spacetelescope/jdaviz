<template>
  <j-tray-plugin
    :copy_api_icon="copy_api_icon"
    :config="config"
    plugin_key="Model Fitting"
    v-model:api_hints_enabled="api_hints_enabled"
    :description="docs_description"
    :link="docs_link || 'https://jdaviz.readthedocs.io/en/'+vdocs+'/'+config+'/plugins.html#model-fitting'"
    :popout_button="popout_button"
    v-model:scroll_to="scroll_to">

    <j-flex-row v-if="(config=='cubeviz' || config=='deconfigged') && has_cube_data">
      <plugin-switch
        v-model:value="cube_fit"
        label="Cube Fit"
        api_hint="plg.cube_fit ="
        :api_hints_enabled="api_hints_enabled"
        hint="Whether to fit to an extracted spectrum or full cube."
      />
    </j-flex-row>

    <!-- for mosviz, the entries change on row change
         for cubeviz, the entries change when toggling "cube fit"
         so let's always show the dropdown for those cases to make the selection clear -->
    <plugin-dataset-select
      :items="dataset_items"
      v-model:selected="dataset_selected"
      :show_if_single_entry="['mosviz', 'cubeviz', 'deconfigged'].indexOf(config) !== -1 || api_hints_enabled"
      label="Data"
      api_hint="plg.dataset ="
      :api_hints_enabled="api_hints_enabled"
      hint="Select the data set to be fitted."
    />

    <plugin-subset-select
      :items="spectral_subset_items"
      v-model:selected="spectral_subset_selected"
      :show_if_single_entry="true"
      label="Spectral region"
      api_hint="plg.spectral_subset ="
      :api_hints_enabled="api_hints_enabled"
      hint="Select spectral region to fit."
    />

    <j-flex-row v-if="!spectral_subset_valid">
      <span class="v-messages v-messages__message text--secondary" style="color: red !important">
          Selected dataset and spectral subset do not overlap
      </span>
    </j-flex-row>

    <j-plugin-section-header>Model Components</j-plugin-section-header>
    <v-form v-model="formValidModelComponent">
      <j-flex-row v-if="model_comp_items">
        <v-select
          variant="underlined"
          attach
          :items="model_comp_items.map(i => i.label)"
          v-model="model_comp_selected"
          :label="api_hints_enabled ? 'plg.model_component =' : 'Model Component'"
          :class="api_hints_enabled ? 'api-hint' : null"
          hint="Select a model component to add."
          persistent-hint
        ></v-select>
      </j-flex-row>

      <j-flex-row v-if="display_order">
        <v-text-field
          variant="underlined"
          type="number"
          v-model.number="poly_order"
          :label="api_hints_enabled ? 'plg.poly_order' : 'Order'"
          :class="api_hints_enabled ? 'api-hint' : null"
          :error-messages="poly_order_invalid_msg"
          hint="Order of polynomial to fit."
          persistent-hint
        >
        </v-text-field>
      </j-flex-row>

      <plugin-auto-label
        v-model:value="comp_label"
        @update:value="sanitizeCompLabel"
        :default="comp_label_default"
        v-model:auto="comp_label_auto"
        :invalid_msg="comp_label_invalid_msg"
        api_hint="plg.model_component_label ="
        :api_hints_enabled="api_hints_enabled"
        hint="Label for this new model component."
      ></plugin-auto-label>

      <j-flex-row justify="end">
        <j-tooltip tipid='plugin-model-fitting-add-model'>
          <plugin-action-button
            :disabled="!form_valid_model_component || comp_label_invalid_msg.length > 0 || dataset_items.length === 0"
            :results_isolated_to_plugin="true"
            :api_hints_enabled="api_hints_enabled"
            @click="add_model"
          >
            {{ api_hints_enabled ?
              'plg.create_model_component()'
              :
              'Add Component'
            }}
          </plugin-action-button>
        </j-tooltip>
      </j-flex-row>
      <j-flex-row v-if="dataset_items.length === 0">
        <span class="v-messages v-messages__message text--secondary" style="color: red !important">
          Compatible data must be loaded to add a model component.
        </span>
      </j-flex-row>
    </v-form>

    <div v-if="component_models.length">
      <j-plugin-section-header>Model Parameters</j-plugin-section-header>
      <j-flex-row justify="end">
        <j-tooltip tipid='plugin-model-fitting-reestimate-all'>
          <v-btn
            rounded="0"
            :elevation=0
            x-small
            density="compact"
            color="turquoise"
            theme="dark"
            style="padding-left: 8px; padding-right: 6px;"
            @click="reestimate_model_parameters(null)">
 <v-icon start small style="margin-right: 2px">mdi-restart</v-icon>
            Re-estimate free parameters
          </v-btn>
        </j-tooltip>
      </j-flex-row>
      <j-flex-row>
        <v-expansion-panels accordion>
          <v-expansion-panel
            v-for="item in component_models" :key="item.id"
          >
            <v-expansion-panel-title v-slot="{ open }">
              <v-row class="vuetify2" no-gutters align="center">
                <v-col cols=3>
                  <v-btn @click.stop="remove_model(item.id)" variant="text" style="width: 60%">
 <v-icon>mdi-close-circle</v-icon>
                  </v-btn>
                </v-col>
                <v-col cols=9 class="text--secondary" :style="componentInEquation(item.id) ? '': 'color: #80808087 !important'">
                  <j-flex-row>
                    <b>{{ item.id }}</b>&nbsp;({{ item.model_type }})
                  </j-flex-row>
                  <j-flex-row v-for="param in item.parameters">
                    <span style="white-space: nowrap; overflow-x: clip; width: calc(100% - 24px); margin-right: -48px">
                      {{ param.name }} = {{ param.value }}
                    </span>
                  </j-flex-row>
                </v-col>
              </v-row>
            </v-expansion-panel-title>
            <v-expansion-panel-text class="plugin-expansion-panel-content">
              <j-flex-row v-if="!item.compat_display_units">
                <v-alert :type="componentInEquation(item.id) ? 'error' : 'warning'">
                  <b>{{ item.id }}</b> is inconsistent with the current display units so cannot be used in the model equation.
                  Create a new model component or re-estimate the free parameters based on the current display units.
                  <j-flex-row justify="end" style="padding-top: 12px; padding-right: 2px">
                    <j-tooltip tipid='plugin-model-fitting-reestimate'>
                      <v-btn
                        rounded="0"
                        :elevation=0
                        x-small
                        density="compact"
                        color="turquoise"
                        theme="dark"
                        style="padding-left: 8px; padding-right: 6px;"
                        @click="reestimate_model_parameters(item.id)">
 <v-icon start small style="margin-right: 2px">mdi-restart</v-icon>
                        Re-estimate free parameters
                      </v-btn>
                    </j-tooltip>
                  </j-flex-row>
                </v-alert>
              </j-flex-row>
              <j-flex-row v-if="item.compat_display_units && !componentInEquation(item.id)">
                <v-alert type="info">
                  <b>{{ item.id }}</b> model component not in equation
                </v-alert>
              </j-flex-row>
              <j-flex-row v-if="item.compat_display_units" justify="end" style="padding-top: 12px; padding-right: 2px">
                <j-tooltip tipid='plugin-model-fitting-reestimate'>
                  <v-btn
                    rounded="0"
                    :elevation=0
                    x-small
                    density="compact"
                    color="turquoise"
                    theme="dark"
                    style="padding-left: 8px; padding-right: 6px;"
                    @click="reestimate_model_parameters(item.id)">
 <v-icon start small style="margin-right: 2px">mdi-restart</v-icon>
                    Re-estimate free parameters
                  </v-btn>
                </j-tooltip>
              </j-flex-row>
              <j-flex-row v-if="item.model_type === 'Spline1D'">
                <v-alert type="info">
                  To view Spline1D parameters, please open the fitter parameters section below.               </v-alert>
              </j-flex-row>
              <v-div
                v-for="param in item.parameters"
                :style="componentInEquation(item.id) ? '': 'opacity: 0.3'"
              >
                <v-row
                  justify="left"
                  align="center"
                  class="py-0 my-0 vuetify2">
                <v-col cols=12 class="py-my-0">
                  <j-tooltip tipid='plugin-model-fitting-param-fixed'>
                    <v-checkbox v-model="param.fixed" :disabled="!componentInEquation(item.id)" density="compact">
                      <template v-slot:label>
                        <span class="font-weight-bold" style="overflow-wrap: anywhere; font-size: 12pt">
                          {{param.name}}
                        </span>
                      </template>
                    </v-checkbox>
                  </j-tooltip>
                </v-col>
                </v-row>
                <v-row
                  justify="left"
                  align="center"
                  class="py-0 my-0 vuetify2">
                  <v-col class="py-my-0">
                    <v-text-field
                      variant="underlined"
                      density="compact"
                      v-model="param.value"
                    >
                    </v-text-field>
                  </v-col>
                  <v-col v-if="param.std" style="padding-bottom: 22px">
                    &#177; {{roundUncertainty(param.std)}}
                  </v-col>
                  <v-col style="font-size: 10pt" class="py-my-0">
                    {{ param.unit.replace("Angstrom", "&#8491;") }}
                  </v-col>
                </v-row>
                <v-divider></v-divider>
              </v-div>
            </v-expansion-panel-text>
          </v-expansion-panel>
        </v-expansion-panels>
      </j-flex-row>
    </div>

    <div v-if="component_models.length">
      <j-plugin-section-header>Equation Editor</j-plugin-section-header>
      <plugin-auto-label
        v-model:value="model_equation"
        :default="model_equation_default"
        v-model:auto="model_equation_auto"
        :invalid_msg="model_equation_invalid_msg"
        :label="api_hints_enabled ? 'plg.equation =' : null"
        :class="api_hints_enabled ? 'api-hint' : null"
        hint="Enter an equation specifying how to combine the component models, using their model IDs and basic arithmetic operators (ex. component1+component2)."
      ></plugin-auto-label>

      <j-plugin-section-header>Fit Model</j-plugin-section-header>
      <j-flex-row v-if="cube_fit">
        <span class="v-messages v-messages__message text--secondary">
            Note: cube fit results are not logged to table.
        </span>
      </j-flex-row>
      <j-flex-row v-if="fitter_items">
        <v-select
          variant="underlined"
          attach
          :items="fitter_items.map(i => i.label)"
          v-model="fitter_selected"
          :label="api_hints_enabled ? 'plg.fitter =' : 'Fitter Component'"
          :class="api_hints_enabled ? 'api-hint' : null"
          hint="Select a fitter for the model."
          persistent-hint
        ></v-select>
      </j-flex-row>
      <j-flex-row v-if="fitter_error">
        <span class="v-messages v-messages__message text--secondary" style="color: red !important">
            {{ fitter_error }}
        </span>
      </j-flex-row>
      <v-expansion-panels accordion v-if="fitter_parameters.parameters.length">
         <v-expansion-panel>
              <v-expansion-panel-title v-slot="{ open }">
                <span style="padding: 6px">Fitter Parameters</span>
              </v-expansion-panel-title>
              <v-expansion-panel-text class="plugin-expansion-panel-content">
              <div v-for="item in fitter_parameters.parameters">
                <v-switch v-if="isBoolean(item.value)"
                  v-model="item.value"
                  color="primary"
                  :hint="parameter_hints[item.name]"
                  persistent-hint>
                    <template v-slot:label>
                        <j-api-hint v-if="api_hints_enabled" style="overflow-wrap: anywhere; font-size: 8pt">
                          {{ `plg.set_fitter_parameter('${item.name}', ${item.value.toString()[0].toUpperCase() + item.value.toString().slice(1)})` }}
                        </j-api-hint>
                        <span v-else class="font-weight-bold" style="overflow-wrap: anywhere; font-size: 12pt">
                          {{ item.name }}
                        </span>
                     </template>
                </v-switch>
                <v-text-field
                    variant="underlined"
                    v-else
                    v-model.number="item.value"
                    type="number"
                    :min="item.name === 'degree' ? 1 : undefined"
                    :max="item.name === 'degree' ? 5 : undefined"
                    :rules="item.name === 'degree' ? [v => (v >= 1 && v <= 5) || 'Degree must be between 1 and 5.'] : []"
                    style="padding-top: 0px; margin-top: 14px; margin-bottom: 10px;"
                    :label="api_hints_enabled ? `plg.set_fitter_parameter('${item.name}', ${item.value})` : item.name"
                    :class="api_hints_enabled ? 'api-hint' : null"
                  ></v-text-field>
              </div>
              </v-expansion-panel-text>
         </v-expansion-panel>
      </v-expansion-panels accordion>
      <plugin-add-results
        v-model:label="results_label"
        :label_default="results_label_default"
        v-model:label_auto="results_label_auto"
        :label_invalid_msg="results_label_invalid_msg"
        :label_overwrite="results_label_overwrite"
        label_hint="Label for the model"
        :add_to_viewer_items="add_to_viewer_items"
        v-model:add_to_viewer_selected="add_to_viewer_selected"
        :add_to_viewer_create_new_items="add_to_viewer_create_new_items"
        v-model:add_to_viewer_create_new_selected="add_to_viewer_create_new_selected"
        v-model:add_to_viewer_label_value="add_to_viewer_label_value"
        :add_to_viewer_label_default="add_to_viewer_label_default"
        v-model:add_to_viewer_label_auto="add_to_viewer_label_auto"
        :add_to_viewer_label_invalid_msg="add_to_viewer_label_invalid_msg"
        action_label="Fit Model"
        action_tooltip="Fit the model to the data"
        :action_disabled="model_equation_invalid_msg.length > 0 || !spectral_subset_valid"
        :action_spinner="spinner"
        add_results_api_hint='plg.add_results'
        action_api_hint='plg.calculate_fit(add_data=True)'
        :api_hints_enabled="api_hints_enabled"
        :disabled = "dataset_selected === ''"
        @click:action="apply"
      >
        <div v-if="(config!=='cubeviz' && config!=='deconfigged') || !cube_fit">
          <j-flex-row>
            <plugin-switch
              v-model:value="residuals_calculate"
              label="Calculate residuals"
              api_hint="plg.residuals_calculate = "
              :api_hints_enabled="api_hints_enabled"
              hint="Whether to compute and export residuals (data minus model)."
              persistent-hint
            />
          </j-flex-row>

          <plugin-auto-label
            v-if="residuals_calculate"
            v-model:value="residuals_label"
            :default="residuals_label_default"
            v-model:auto="residuals_label_auto"
            :invalid_msg="residuals_label_invalid_msg"
            label="Residuals Data Label"
            api_hint="plg.residuals ="
            :api_hints_enabled="api_hints_enabled"
            hint="Label for the residuals.  Data entry will not be loaded into the viewer automatically."
          ></plugin-auto-label>

          <j-flex-row v-if="!spectral_subset_valid">
            <span class="v-messages v-messages__message text--secondary" style="color: red !important">
                Cannot calculate fit: selected dataset and spectral subset do not overlap
            </span>
          </j-flex-row>

          <j-flex-row v-if="non_finite_uncertainty_mismatch">
            <span class="v-messages v-messages__message text--secondary" style="color: red !important">
                "Non-finite uncertainties exist in the selected data, these data points will be excluded from the fit."
            </span>
          </j-flex-row>

        </div>
      </plugin-add-results>

      <j-flex-row>
        <span class="v-messages v-messages__message text--secondary">
            If fit is not sufficiently converged, click Fit Model again to run additional iterations.
        </span>
      </j-flex-row>

      <j-plugin-section-header>Results History</j-plugin-section-header>
      <jupyter-widget v-if="table_widget" :widget="table_widget" :key="table_widget"></jupyter-widget>
    </div>
  </j-tray-plugin>
</template>

<script>
  export default {
    created() {
      this.sanitizeCompLabel = (v) => {
        // strip non-word character entries
        this.comp_label = v.replace(/[\W]+/g, '');
      }
    },
    computed: {
      formValidModelComponent: {
        get() {
          return this.form_valid_model_component
        },
        set(value) {
          this.form_valid_model_component = value === true
        }
      }
    },
    methods: {
      componentInEquation(componentId) {
        return this.model_equation.replace(/\s/g, '').split(/[+*\/-]/).indexOf(componentId) !== -1
      },
      roundUncertainty(uncertainty) {
        return uncertainty.toPrecision(2)
      },
      isBoolean(val) {
        return val === false || val === true
      }
    }
  }
</script>
