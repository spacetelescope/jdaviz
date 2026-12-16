<template>
  <j-tray-plugin
    :copy_api_icon="copy_api_icon"
    :config="config"
    plugin_key="Export"
    v-model:api_hints_enabled="api_hints_enabled"
    :description="docs_description"
    :link="docs_link || 'https://jdaviz.readthedocs.io/en/'+vdocs+'/'+config+'/plugins.html#export'"
    :popout_button="popout_button"
    v-model:scroll_to="scroll_to">

    <j-multiselect-toggle
      v-if="dev_multi_support"
      v-model:multiselect="multiselect"
      :icon_checktoradial="icon_checktoradial"
      :icon_radialtocheck="icon_radialtocheck"
    ></j-multiselect-toggle>

    <div v-if="viewer_items.length > 0">
      <span class="export-category">Viewers</span>
      <j-flex-row>
        <span class="category-content v-messages v-messages__message text--secondary">Export viewer plot as an image.</span>
      </j-flex-row>
      <plugin-inline-select
        :items="viewer_items"
        v-model:selected="viewer_selected"
        :multiselect="multiselect"
        :single_select_allow_blank="false"
        api_hint="plg.viewer ="
        :api_hints_enabled="api_hints_enabled"
      >
      </plugin-inline-select>
      <j-flex-row class="row-min-bottom-padding">
        <div class="category-content">
          <plugin-select
            :items="viewer_format_items.map(i => i.label)"
            v-model:selected="viewer_format_selected"
            label="Format"
            api_hint="plg.viewer_format ="
            :api_hints_enabled="api_hints_enabled"
            hint="Image format for exporting viewers."
            :disabled="viewer_selected.length == 0"
          />
          <div v-if="viewer_selected.length > 0 && ['png', 'mp4'].includes(viewer_format_selected)">
            <j-flex-row>
              <plugin-switch
                v-model:value="image_custom_size"
                label="Custom Resolution"
                api_hint="plg.image_custom_size = "
                :api_hints_enabled="api_hints_enabled"
                hint="Set custom size/resolution for the exported image."
              />
            </j-flex-row>
            <j-flex-row v-if="image_custom_size">
              <v-text-field
                variant="underlined"
                ref="image_width"
                type="number"
                :label="api_hints_enabled ? 'plg.image_width =' : 'Width'"
                :class="api_hints_enabled ? 'api-hint' : null"
                v-model.number="image_width"
                hint="Width in pixels"
                persistent-hint
                :rules="[() => image_width !== '' || 'This field is required',
                        () => image_width >=0 || 'Width must be positive']"
              ></v-text-field>
            </j-flex-row>
            <j-flex-row v-if="image_custom_size">
              <v-text-field
                variant="underlined"
                ref="image_height"
                type="number"
                :label="api_hints_enabled ? 'plg.image_height =' : 'Height'"
                :class="api_hints_enabled ? 'api-hint' : null"
                v-model.number="image_height"
                hint="Height in pixels"
                persistent-hint
                :rules="[() => image_height !== '' || 'This field is required',
                        () => image_height >=0 || 'Height must be positive']"
              ></v-text-field>
            </j-flex-row>
          </div>

        </div>
      </j-flex-row>
      <j-flex-row v-if="viewer_invalid_msg.length> 0">
        <span class="category-content v-messages v-messages__message text--secondary" style="color: red !important">
                  {{viewer_invalid_msg}}
        </span>
      </j-flex-row>
      <div v-if="viewer_selected.length > 0 && viewer_format_selected === 'mp4'" class="row-min-bottom-padding">
        <div v-if="movie_enabled">
          <v-row class="row-min-bottom-padding vuetify2">
            <v-col>
              <v-text-field
                variant="underlined"
                v-model.number="i_start"
                class="mt-0 pt-0"
                type="number"
                :rules="[() => i_start>=0 || 'Must be at least zero.']"
                label="Start"
                hint="Start Slice"
                persistent-hint
              ></v-text-field>
            </v-col>
            <v-col>
              <v-text-field
                variant="underlined"
                v-model.number="i_end"
                class="mt-0 pt-0"
                type="number"
                :rules="[() => i_end>i_start || 'Must be larger than Start Slice.']"
                label="End"
                hint="End Slice"
                persistent-hint
              ></v-text-field>
            </v-col>
          </v-row>
          <v-row class="row-min-bottom-padding vuetify2">
            <v-col>
              <v-text-field
                variant="underlined"
                v-model.number="movie_fps"
                class="mt-0 pt-0"
                type="number"
                :rules="[() => movie_fps>0 || 'Must be positive.']"
                label="FPS"
                hint="Frame rate"
                persistent-hint
              ></v-text-field>
            </v-col>
          </v-row>
        </div>
        <div v-else>
          <v-alert type='warning' style="margin-left: -12px; margin-right: -12px">
            opencv-python required to export to movie
          </v-alert>
        </div>
      </div>
    </div>

    <div v-if="dataset_items.length > 0 && serverside_enabled">
      <span class="export-category">Generated Data</span>
      <j-flex-row>
        <span class="category-content v-messages v-messages__message text--secondary">Export data generated by plugins.</span>
      </j-flex-row>
      <plugin-inline-select
        :items="dataset_items"
        v-model:selected="dataset_selected"
        :multiselect="multiselect"
        :single_select_allow_blank="false"
        api_hint="plg.dataset ="
        :api_hints_enabled="api_hints_enabled"
      >
      </plugin-inline-select>

      <j-flex-row v-if="data_invalid_msg.length> 0">
        <span class="category-content v-messages v-messages__message text--secondary" style="color: red !important">
                  {{data_invalid_msg}}
        </span>
      </j-flex-row>
      <j-flex-row class="row-min-bottom-padding">
        <div class="category-content">
          <plugin-select
            :items="dataset_format_items.map(i => i.label)"
            v-model:selected="dataset_format_selected"
            label="Format"
            api_hint="plg.dataset_format ="
            :api_hints_enabled="api_hints_enabled"
            hint="Format for exporting datasets."
            :disabled="dataset_selected.length == 0"
          />
        </div>
      </j-flex-row>
    </div>

    <div v-if="subset_items.length > 0 && serverside_enabled">
      <span class="export-category">Subsets</span>
      <j-flex-row>
        <span class="category-content v-messages v-messages__message text--secondary">Export spatial subset as astropy region or spectral subset as specutils SpectralRegion.</span>
      </j-flex-row>
      <plugin-inline-select
        :items="subset_items"
        v-model:selected="subset_selected"
        :multiselect="multiselect"
        :single_select_allow_blank="false"
        api_hint="plg.subset ="
        :api_hints_enabled="api_hints_enabled"
      >
      </plugin-inline-select>

      <j-flex-row v-if="subset_invalid_msg.length> 0">
        <span class="category-content v-messages v-messages__message text--secondary" style="color: red !important">
                  {{subset_invalid_msg}}
        </span>
      </j-flex-row>

      <j-flex-row class="row-min-bottom-padding">
        <div class="category-content">
          <plugin-select
            :items="subset_format_items.map(i => i.label)"
            v-model:selected="subset_format_selected"
            label="Format"
            api_hint="plg.subset_format ="
            :api_hints_enabled="api_hints_enabled"
            hint="Format for exporting subsets."
            :disabled="subset_selected == null || subset_selected.length == 0"
          />
        </div>
      </j-flex-row>

      <j-flex-row v-if="subset_format_invalid_msg.length> 0">
        <span class="category-content v-messages v-messages__message text--secondary" style="color: red !important">
          {{subset_format_invalid_msg}}
        </span>
      </j-flex-row>

    </div>

    <div v-if="plugin_table_items.length > 0 && serverside_enabled">
      <span class="export-category">Plugin Tables</span>
      <j-flex-row>
        <span class="category-content v-messages v-messages__message text--secondary">Export table from a plugin to a file.</span>
      </j-flex-row>
      <plugin-inline-select
        :items="plugin_table_items"
        v-model:selected="plugin_table_selected"
        :multiselect="multiselect"
        :single_select_allow_blank="false"
        api_hint="plg.table ="
        :api_hints_enabled="api_hints_enabled"
      >
      </plugin-inline-select>
      <j-flex-row class="row-min-bottom-padding">
        <div class="category-content">
          <plugin-select
            :items="plugin_table_format_items.map(i => i.label)"
            v-model:selected="plugin_table_format_selected"
            label="Format"
            api_hint="plg.table_format ="
            :api_hints_enabled="api_hints_enabled"
            hint="File format for exporting plugin tables."
            :disabled="plugin_table_selected.length == 0"
          />
        </div>
      </j-flex-row>
    </div>

    <div v-if="plugin_plot_items.length > 0">
      <span class="export-category">Plugin Plots</span>
      <j-flex-row>
        <span class="category-content v-messages v-messages__message text--secondary">Export plot from a plugin as an image.</span>
      </j-flex-row>
      <plugin-inline-select
        :items="plugin_plot_items"
        v-model:selected="plugin_plot_selected"
        :multiselect="multiselect"
        :single_select_allow_blank="false"
        api_hint="plg.plugin_plot ="
        :api_hints_enabled="api_hints_enabled"
      >
      </plugin-inline-select>
      <jupyter-widget
          v-if='plugin_plot_selected_widget.length > 0'
          style="position: absolute; left: -100%"
          :widget="plugin_plot_selected_widget"
          :key="plugin_plot_selected_widget"/>
      <j-flex-row class="row-min-bottom-padding">
        <div class="category-content">
          <plugin-select
            :items="plugin_plot_format_items.map(i => i.label)"
            v-model:selected="plugin_plot_format_selected"
            label="Format"
            api_hint="plg.plugin_plot_format ="
            :api_hints_enabled="api_hints_enabled"
            hint="File format for exporting plugin plots."
            :disabled="plugin_plot_selected.length == 0"
          />
        </div>
      </j-flex-row>
    </div>

    <v-row v-if="serverside_enabled" class="row-no-outside-padding row-min-bottom-padding vuetify2">
      <v-col>
        <v-text-field
          variant="underlined"
          :model-value="filepath"
          :label="api_hints_enabled ? 'plg.filepath' : 'Filepath'"
          :class="api_hints_enabled ? 'api-hint' : null"
          hint="Filepath export location.  If filename is not a full path, the filepath will include the default export directory."
          persistent-hint
          disabled
        ></v-text-field>
      </v-col>
    </v-row>

    <div style="display: grid; position: relative"> <!-- overlay container -->
    <div style="grid-area: 1/1">

    <plugin-auto-label
      v-model:value="filename_value"
      :default="filename_default"
      v-model:trunc="filename_trunc"
      v-model:auto="filename_auto"
      :invalid_msg="filename_invalid_msg"
      label="Filename"
      api_hint="plg.filename = "
      :api_hints_enabled="api_hints_enabled"
      hint="Export to a file on disk."
    ></plugin-auto-label>

    <j-flex-row justify="end">
      <j-tooltip v-if="movie_recording" tooltipcontent="Interrupt recording and delete movie file">
          <plugin-action-button
             :results_isolated_to_plugin="true"
             @click="interrupt_recording"
             :disabled="!movie_recording"
          >
            <v-icon>stop</v-icon>
          </plugin-action-button>
      </j-tooltip>

      <plugin-action-button
        :results_isolated_to_plugin="true"
        @click="export_from_ui"
        :spinner="spinner"
        :api_hints_enabled="api_hints_enabled"
        :disabled="filename_value.length === 0 ||
                   movie_recording ||
                   subset_invalid_msg.length > 0 ||
                   data_invalid_msg.length > 0 ||
                   subset_format_invalid_msg.length > 0 ||
                   viewer_invalid_msg.length > 0 ||
                   (viewer_selected.length > 0 && viewer_format_selected == 'mp4' && !movie_enabled)"
      >
        {{ api_hints_enabled ?
          'plg.export()'
          :
          'Export'
        }}
      </plugin-action-button>
    </div>

      <v-overlay
        absolute contained
        opacity=0.5
        :model-value="overwrite_warn"
        :zIndex=3
        style="grid-area: 1/1;
               margin-left: -24px;
               margin-right: -24px">

      <v-card color="primary" elevation=4 class="overwrite-card">
        <v-card-text width="100%" class="overwrite-card-text">
          <div class="white--text">
            A file named "{{ filename_trunc }}" is already on disk. Overwrite?
          </div>
        </v-card-text>

        <v-card-actions class="overwrite-card-actions">
          <j-flex-row justify="end">
            <v-btn rounded="2" small color="secondary" variant="flat" class="mr-2" @click="overwrite_warn=false">Cancel</v-btn>
            <v-btn rounded="2" small color="accent" variant="flat" class="mr-4" @click="overwrite_from_ui">Overwrite</v-btn>
          </j-flex-row>
        </v-card-actions>


      </v-card>

      </v-overlay>
    </div>

    </v-row>

  </j-tray-plugin>
</template>

<style scoped>
  .export-category {
    margin-top: 24px;
    margin-left: 20px;
    margin-right: 20px;
    display: block;
    text-align: center;
    overflow: hidden;
    white-space: nowrap;
    text-transform: uppercase;
    color: gray;
    font-weight: 500;
  }
  .category-content {
    margin-left: 32px;
    width: 100%;
    padding-right: 24px;
  }

  .overwrite-card-text {
    padding-top: 8px !important;
    padding-bottom: 4px !important;
  }

  .overwrite-card-actions {
  min-height: 40px !important;
  padding-top: 4px !important;
  padding-bottom: 8px !important;
  }

</style>
