<template>
  <j-tray-plugin
    :copy_api_icon="copy_api_icon"
    :description="docs_description"
    :link="docs_link || 'https://jdaviz.readthedocs.io/en/'+vdocs+'/'+config+'/plugins.html#line-lists'"
    :disabled_msg="disabled_msg"
    :popout_button="popout_button"
    v-model:scroll_to="scroll_to">

    <plugin-viewer-select
       :items="viewer_items"
       v-model:selected="viewer_selected"
       label="Viewer"
       :show_if_single_entry="false"
       hint="Select a viewer to show lines."
    />

    <j-plugin-section-header>Identified Line</j-plugin-section-header>
    <j-flex-row>
      <j-docs-link>Highlight a line and identify its name by using the line selection tool in the spectrum viewer.</j-docs-link>
    </j-flex-row>
    <j-flex-row v-if="rs_enabled">
      <j-tooltip v-if='identify_label' tipid='plugin-line-lists-line-identify-chip-active'>
        <v-chip
          v-if="identify_label"
          label=true
          @click="set_identify(null)">
          <img class="color-to-accent" :src="identify_line_icon" width="20"/> {{ identify_label }}
        </v-chip>
      </j-tooltip>
      <j-tooltip v-else tipid='plugin-line-lists-line-identify-chip-inactive'>
        <v-chip label=true>
          <img class="invert-if-dark" :src="identify_line_icon" width="20"/> no line selected
        </v-chip>
      </j-tooltip>
    </j-flex-row>

    <j-plugin-section-header>Redshift</j-plugin-section-header>
    <j-flex-row>
      <j-docs-link>Shift spectral lines according to a specific redshift. Only enabled if at least one line is plotted.</j-docs-link>
    </j-flex-row>
    <j-flex-row style='margin-bottom: 0px'>
      <v-slider
        :model-value="rs_slider"
        @update:modelValue="throttledSlider"
        @end="slider_reset"
        class="align-center"
        :max="rs_slider_half_range"
        :min="-rs_slider_half_range"
        :step="rs_slider_step"
        hide-details
        :disabled="!rs_enabled"
      >
      </v-slider>
    </j-flex-row>
    <j-flex-row style='margin-top: -24px'>
      <span class='text--secondary' style='max-width: 30%; white-space: nowrap;'>-{{rs_slider_half_range}}</span>
      <v-spacer/>
      <span class='text--secondary' style='max-width: 30%; white-space: nowrap;'>+{{rs_slider_half_range}}</span>
    </j-flex-row>

    <v-row class="row-no-outside-padding row-min-bottom-padding vuetify2">
      <v-col>
        <v-text-field
          variant="underlined"
          :model-value='rs_redshift'
          @update:modelValue='setRedshiftFloat'
          @blur="unpause_tables"
          :step="rs_slider_step"
          class="mt-0 pt-0"
          type="number"
          label="Redshift"
          hint="Redshift"
          :disabled="!rs_enabled"
        ></v-text-field>
      </v-col>
      <v-col cols=3>
        <span></span>
      </v-col>
    </v-row>

    <v-row class="row-no-outside-padding vuetify2">
      <v-col>
        <v-text-field
          variant="underlined"
          :model-value="rs_rv"
          @update:modelValue='setRVFloat'
          @blur="unpause_tables"
          :step="rs_rv_step"
          class="mt-0 pt-0"
          type="number"
          label="RV"
          hint="Redshift in RV (km/s)"
          :disabled="!rs_enabled"
        ></v-text-field>
      </v-col>
      <v-col cols=3>
        <span :class="[rs_enabled ? 'text--primary' : 'text--secondary']">km/s</span>
      </v-col>
    </v-row>

    <j-plugin-section-header>Preset Line Lists</j-plugin-section-header>
    <j-flex-row>
      <v-select
        variant="underlined"
        :menu-props="{ location: 'bottom start' }"
        attach
        :items="available_lists"
        :model-value="preset_list_selected"
        @update:modelValue="preset_list_selected = $event; list_selected($event)"
        label="Available Line Lists"
        hint="Select a line list to load. Toggle visibility of loaded lines in section below."
        persistent-hint
      ></v-select>
    </j-flex-row>

    <j-flex-row justify="end">
      <j-tooltip tipid='plugin-line-lists-load'>
        <plugin-action-button
          :results_isolated_to_plugin="true"
          @click="load_list">Load List</plugin-action-button>
      </j-tooltip>
    </j-flex-row>


    <j-plugin-section-header>Loaded Lines</j-plugin-section-header>
    <j-custom-toolbar-toggle
      v-if="loaded_lists.length > 0"
      class="mb-4"
      :enabled="custom_toolbar_enabled"
      text="line selection tools in spectrum viewer"
      @toggle-custom-toolbar="toggle_custom_toolbar"
    >
      <img class="invert-if-dark" :src="identify_line_icon" width="20"/>
    </j-custom-toolbar-toggle>

    <j-flex-row class="mt-1">
      <v-expansion-panels accordion>
        <v-expansion-panel v-for="item in loaded_lists" key=":item" class="mb-3">
          <v-expansion-panel-title v-slot="{ open }">
            <v-row class="vuetify2" no-gutters align="center" style="max-width: calc(100% - 26px)">
              <v-col cols=2>
                <v-btn
                  v-if="item != 'Custom'"
                  @click.stop="remove_list(item)"
                  icon
                  variant="text"
                  density="compact"
                >
 <v-icon>mdi-close-circle</v-icon>
                </v-btn>
              </v-col>
              <v-col cols=2>
                <j-tooltip tipid='plugin-line-lists-color-picker'>
                  <plugin-color-picker
                    :value="list_contents[item].color"
                    @color-update="throttledSetColor({listname:item, color: $event})"
                  />
                </j-tooltip>
              </v-col>
              <v-col cols=8>
                <div>{{ item }}</div>
              </v-col>


            </v-row>
          </v-expansion-panel-title>
          <v-expansion-panel-text class="plugin-expansion-panel-content">

            <div v-if="item == 'Custom'" style="padding-top: 16px">
              <j-flex-row class="row-min-bottom-padding" no-gutters>
                  <j-tooltip tipid='plugin-line-lists-line-name' span_style="display: block; width: 100%;">
                    <v-text-field
                      variant="underlined"
                      label="Line Name"
                      v-model="custom_name"
                      density="compact"
                    >
                    </v-text-field>
                  </j-tooltip>
              </j-flex-row>

              <j-flex-row class="row-min-bottom-padding" no-gutters>
                <j-tooltip tipid='plugin-line-lists-custom-rest' span_style="display: block; width: 100%;">
                  <v-text-field
                    variant="underlined"
                    label="Rest Value"
                    v-model="custom_rest"
                    density="compact"
                  >
                  </v-text-field>
                </j-tooltip>
              </j-flex-row>

              <j-flex-row class="row-min-bottom-padding" no-gutters>
                <j-tooltip tipid='plugin-line-lists-custom-unit' span_style="display: block; width: 100%;">
                    <plugin-select
                      no-gutters
                      :items="custom_unit_choices"
                      v-model:selected="custom_unit"
                      label="Unit"
                      density="compact"
                    />
                </j-tooltip>
              </j-flex-row>

              <j-flex-row justify="end">
                <j-tooltip tipid='plugin-line-lists-add-custom-line'>
                  <v-btn color="primary" variant="text" @click="add_custom_line">Add Line</v-btn>
                </j-tooltip>
              </j-flex-row>
            </div>

            <div v-if="list_contents[item].lines.length" class="loaded-lines-content">

              <v-row class="row-no-padding mt-4 mb-3">
                <v-col cols=6 style="padding: 0">
                  <j-tooltip tipid='plugin-line-lists-plot-all-in-list'>
                    <v-btn
                      rounded="0"
                      :elevation=0
                      x-small
                      density="compact"
                      color="turquoise"
                      theme="dark"
                      style="padding-left: 8px; padding-right: 6px;"
                      @click="show_all_in_list(item)">
 <v-icon start small style="margin-right: 2px">mdi-eye</v-icon>
                      Plot All
                    </v-btn>
                  </j-tooltip>
                </v-col>
                <v-col cols=6 style="text-align: right; padding: 0">
                  <j-tooltip tipid='plugin-line-lists-erase-all-in-list'>
                    <v-btn
                      rounded="0"
                      :elevation=0
                      x-small
                      density="compact"
                      color="turquoise"
                      theme="dark"
                      style="padding-left: 8px; padding-right: 6px;"
                      @click="hide_all_in_list(item)">
 <v-icon start small style="margin-right: 2px">mdi-eye-off</v-icon>
                      Erase All
                    </v-btn>
                  </j-tooltip>
                </v-col>
              </v-row>

              <j-flex-row>
                <j-tooltip tipid='plugin-line-lists-spectral-range'>
                  <v-btn
                    icon
                    variant="text"
                    @click="filter_range = !filter_range"
                    style="width: 30px; margin-top: 4px"
                    ><img :class="filter_range ? 'color-to-accent' : 'invert-if-dark'" :src="filter_range_icon" width="20"/>

                  </v-btn>
                </j-tooltip>

                <v-text-field
                  variant="underlined"
                  v-model="lines_filter"
                  append-inner-icon='mdi-magnify'
                  style="padding: 0px 0px; margin-left: 8px; max-width: calc(100% - 38px)"
                  clearable
                  hide-details
                ></v-text-field>
              </j-flex-row>

              <j-flex-row>
                <span class='text--primary' style="overflow-wrap: anywhere; font-size: 10pt;">
                  <b>Medium: {{list_contents[item].medium}}</b>
                </span>
              </j-flex-row>

              <v-divider style="margin-bottom: 8px"></v-divider>

              <j-flex-row v-for="(line, line_ind) in list_contents[item].lines" style="margin-bottom: 0px !important;">
                <div v-if="lineItemVisible(line, lines_filter, filter_range)" style="width: 100%;">

                  <v-row class="row-no-vertical-padding-margin vuetify2" style="margin: 0px">
                    <v-col cols=7  style="padding: 0">
                      <span class='text--primary' style="overflow-wrap: anywhere; font-size: 16pt; padding-top: 3px;">
                        <b>{{line.linename}}</b>
                      </span>
                    </v-col>

                    <v-col cols=2 align="right" style="padding: 0">
                      <j-tooltip tipid='plugin-line-lists-line-identify'>
                        <v-btn
                          icon
                          variant="text"
                          density="compact"
                          @click="set_identify([item, line, line_ind])">
                          <img :class="line.identify ? 'color-to-accent' : 'invert-if-dark'" :src="identify_line_icon" width="20"/>
                        </v-btn>
                      </j-tooltip>
                    </v-col>
                    <v-col cols=3 align="right" style="padding: 0">
                      <j-tooltip tipid='plugin-line-lists-line-visible'>
                        <v-btn
                          :color="line.show ? 'accent' : 'inherit'"
                          icon
                          variant="text"
                          density="compact"
                          @click="change_visible([item, line, line_ind])">
 <v-icon>{{line.show ? "mdi-eye" : "mdi-eye-off"}}</v-icon>
                        </v-btn>
                      </j-tooltip style="padding: 0">
                    </v-col>

                  </v-row>
                  <v-row class="row-min-bottom-padding vuetify2" >
                    <v-col cols=6 style="padding-bottom: 3px; padding-top: 0px">
                      <v-subheader class="pl-0 slider-label" style="height: 16px"><b>Rest</b></v-subheader>
                      <v-text-field
                        variant="underlined"
                        v-model="line.rest"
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
                        @update:modelValue="(e) => change_line_obs({list_name: item, line_ind: line_ind, obs_new: parseFloat(e), avoid_feedback: true})"
                        @blur="unpause_tables"
                        step="0.1"
                        class="mt-0 pt-0"
                        density="compact"
                        type="number"
                        :hint="line.unit"
                        persistent-hint
                      ></v-text-field>
                    </v-col>
                  </v-row>
                </div>
              </j-flex-row>
            </div>
          </v-expansion-panel-text>
        </v-expansion-panel>
      </v-expansion-panels>
    </j-flex-row>

    <v-row class="row-no-padding vuetify2">
      <v-col cols=6>
        <j-tooltip tipid='plugin-line-lists-erase-all'>
          <v-btn
            rounded="0"
            :elevation=0
            x-small
            density="compact"
            color="turquoise"
            theme="dark"
            style="padding-left: 8px; padding-right: 6px;"
            @click="plot_all_lines">
 <v-icon start small style="margin-right: 2px">mdi-eye</v-icon>
            Plot All
          </v-btn>
        </j-tooltip>
      </v-col>
      <v-col cols=6 style="text-align: right">
        <j-tooltip tipid='plugin-line-lists-plot-all'>
          <v-btn
            rounded="0"
            :elevation=0
            x-small
            density="compact"
            color="turquoise"
            theme="dark"
            style="padding-left: 8px; padding-right: 6px;"
            @click="erase_all_lines">
 <v-icon start small style="margin-right: 2px">mdi-eye-off</v-icon>
            Erase All
          </v-btn>
        </j-tooltip>
      </v-col>

    </v-row>

  </j-tray-plugin>
</template>

<script>
  export default {
    data() {
      return {
        preset_list_selected: null
      }
    },
    watch: {
      available_lists: {
        immediate: true,
        handler(lists) {
          if (this.preset_list_selected === null && lists.length) {
            this.preset_list_selected = lists[0]
            this.list_selected(lists[0])
          }
        }
      }
    },
    methods: {
      lineItemVisible(lineItem, lines_filter, filter_range) {
        let text_filter
        if (lines_filter === null || lines_filter.length == 0) {
          text_filter = true
        }
        else{
          // simple exact text search match on the line name for now.
          text_filter = lineItem.linename.toLowerCase().indexOf(lines_filter.toLowerCase()) !== -1
        }

        let in_range
        if (filter_range) {
          in_range = (lineItem.obs > this.spectrum_viewer_min) && (lineItem.obs < this.spectrum_viewer_max)
        }
        else{
          in_range = true
        }

        return (text_filter && in_range)
      }
    },
    created() {
      this.throttledSlider = (v) => {
        // we want the throttle wait to be dynamic (as set by line_lists.py based
        // on the number of currently plotted lines)
        if (this.rs_slider_throttle !== this.throttledSliderCurrWait) {
          // create a new throttle function with the current wait
          if (this.throttledSliderCurr) {
            // console.log("canceling old throttle")
            this.throttledSliderCurr.cancel()
          }
          // console.log("creating new throttle with wait: ", this.rs_slider_throttle)
          this.throttledSliderCurr = _.throttle(
            (v) => { this.rs_slider = v; },
            this.rs_slider_throttle);
          this.throttledSliderCurrWait = this.rs_slider_throttle
        }
        return this.throttledSliderCurr(v)
      },
      this.setRedshiftFloat = (v) => {
        this.rs_redshift = parseFloat(v)
      }
      this.setRVFloat = (v) => {
        this.rs_rv = parseFloat(v)
      }
      this.throttledSetColor = _.throttle(
        (v) => { this.set_color(v) },
        100);
    }
  }
</script>

<style>
  .v-slider {
    margin: 0px !important;
  }

  .linelist-color-menu {
      font-size: 16px;
      padding-left: 16px;
      border: 2px solid rgba(0,0,0,0.54);
  }

  .loaded-lines-content {
    width: 100%;
    box-sizing: border-box;
    padding-left: 8px;
    padding-right: 8px;
  }

</style>
