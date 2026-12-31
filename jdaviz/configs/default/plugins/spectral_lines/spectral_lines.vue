<template>
  <j-tray-plugin
    :description="docs_description || 'Plot spectral lines.'"
    :link="docs_link"
    :irrelevant_msg="irrelevant_msg"
    :disabled_msg="disabled_msg"

  >

    <j-plugin-section-header>Add Spectral Lines</j-plugin-section-header>

    <plugin-loaders-panel
      v-if="!server_is_remote"
      v-model:loader_panel_ind="loader_panel_ind"
      :loader_items="loader_items"
      v-model:loader_selected="loader_selected"
      :api_hints_enabled="api_hints_enabled"
      :api_hints_obj="api_hints_obj"
      style="margin-bottom: 12px"
    ></plugin-loaders-panel>

    <j-plugin-section-header>Select Component to Modify</j-plugin-section-header>
    <plugin-editable-select
      v-model:mode="component_mode"
      v-model:edit_value="component_edit_value"
      :items="component_items"
      v-model:selected="component_selected"
      label="Component"
      api_hint="plg.component ="
      api_hint_add="plg.add_component"
      api_hint_rename="plg.rename_component"
      api_hint_remove="plg.remove_component"
      :api_hints_enabled="api_hints_enabled"
      hint="Current selected kinematic component. Select or create new to modify."
    ></plugin-editable-select>

    <div v-if="component_selected!==''">
      <j-plugin-section-header>Set Component Redshift</j-plugin-section-header>

      <j-flex-row>
        <v-text-field
          variant="underlined"
          v-model.number="redshift"
          type="number"
          step="0.0001"
          label="Redshift"
          hint="Redshift for all lines in the currently selected component."
          persistent-hint
        ></v-text-field>
      </j-flex-row>

      <j-flex-row class="row-min-bottom-padding vuetify2">
        <v-slider
          :model-value="redshift_slider"
          @update:modelValue="throttledRedshiftSlider"
          @end="slider_reset"
          class="align-center"
          :min="-redshift_slider_half_range"
          :max="redshift_slider_half_range"
          :step="redshift_slider_step"
          hide-details
        ></v-slider>
      </j-flex-row>
      <j-flex-row style="margin-top: -24px; margin-bottom: 12px">
        <span class="text--secondary" style="max-width: 30%; white-space: nowrap;">{{ (-redshift_slider_half_range).toFixed(3) }}</span>
        <v-spacer/>
        <span class="text--secondary" style="max-width: 30%; white-space: nowrap;">+{{ redshift_slider_half_range.toFixed(3) }}</span>
      </j-flex-row>

      <div v-if="component_lines.length">
        <j-plugin-section-header>Lines in Component</j-plugin-section-header>

        <div v-for="(line, line_ind) in component_lines" :key="line_ind" style="width: 100%">
          <v-row class="row-no-vertical-padding-margin vuetify2" style="margin: 0px">
            <v-col cols=9 style="padding: 0">
              <span class='text--primary' style="overflow-wrap: anywhere; font-size: 16pt; padding-top: 3px;">
                <b>{{ line.linename }}</b>
              </span>
            </v-col>
            <v-col cols=3 align="right" style="padding: 0">
              <v-btn
                :color="line.show ? 'accent' : 'inherit'"
                icon
                variant="text"
                density="compact"
                @click="toggle_line_visibility(line_ind)">
                <v-icon>{{ line.show ? "mdi-eye" : "mdi-eye-off" }}</v-icon>
              </v-btn>
            </v-col>
          </v-row>
          <v-row class="row-min-bottom-padding vuetify2">
            <v-col cols=6 style="padding-bottom: 3px; padding-top: 0px">
              <v-subheader class="pl-0 slider-label" style="height: 16px"><b>Rest</b></v-subheader>
              <v-text-field
                variant="underlined"
                :model-value="line.rest"
                class="mt-0 pt-0"
                density="compact"
                :hint="line.unit"
                persistent-hint
                disabled
              ></v-text-field>
            </v-col>
            <v-col cols=6 style="padding-top: 0px">
              <v-subheader class="pl-0 slider-label" style="height: 16px"><b>Observed</b></v-subheader>
              <v-text-field
                variant="underlined"
                :model-value="line.obs"
                class="mt-0 pt-0"
                density="compact"
                :hint="line.unit"
                persistent-hint
                disabled
              ></v-text-field>
            </v-col>
          </v-row>
        </div>
      </div>
    </div>

  </j-tray-plugin>
</template>

<script>
export default {
  created() {
    this.throttledRedshiftSlider = _.throttle(
      (value) => { this.redshift_slider = value }, 100)
  }
}
</script>