<template>
  <v-container>

    <div class="invert-if-dark" style="font-size: 10px; color: rgba(0, 0, 0, 0.6); margin-bottom: 5px;">
      Load a table of sources with RA/Dec and/or X/Y positions.
      <span v-if="dev_spectral_lines">
        For loading a table of spectral lines, see the "Spectral Lines" format.
      </span>
      For other generic tabular data, use the "Generic Catalog" format.
    </div>

    <plugin-select v-if="extension_items.length"
      :items="extension_items"
      :exists_in_dc="existing_data_in_dc"
      v-model:selected="extension_selected"
      :show_if_single_entry="true"
      :multiselect="extension_multiselect"
      :search="extension_items.length > 3"
      label="Extension"
      api_hint="ldr.importer.extension ="
      :api_hints_enabled="api_hints_enabled"
      hint="Table extension(s) to import. If multiple selected, only columns common to all selected tables will be available for import. If column names differ, it is recommended to load tables individually."
    ></plugin-select>

    <div v-if="no_common_col_msg !== ''" style="font-size: 10px; color: red; margin-bottom: 5px;">
      {{ no_common_col_msg }}
    </div>

    <div v-if="!input_has_extensions || (extension_selected && extension_selected.length > 0 && no_common_col_msg === '')">
      <j-plugin-section-header>Select coordinate columns</j-plugin-section-header>

      <div class="invert-if-dark" style="font-size: 10px; color: rgba(0, 0, 0, 0.6); margin-bottom: 5px;">
        Select RA/Dec and/or X/Y pair to enable import. Pixel positions
        are w.r.t the image viewer reference data.
      </div>

      <plugin-select
        :items="col_ra_items.map(i => i.label)"
        :search="true"
        v-model:selected="col_ra_selected"
        label="RA"
        hint="Column corresponding to RA coordinate."
        api_hint="ldr.importer.col_ra ="
        :api_hints_enabled="api_hints_enabled"
      ></plugin-select>

      <plugin-select v-if="!col_ra_has_unit"
        :items="col_ra_unit_items.map(i => i.label)"
        :search="true"
        v-model:selected="col_ra_unit_selected"
        label="RA Unit"
        hint="Unit for RA coordinate."
        api_hint="ldr.importer.col_ra_unit ="
        :api_hints_enabled="api_hints_enabled"
      ></plugin-select>

      <plugin-select
        :items="col_dec_items.map(i => i.label)"
        :search="true"
        v-model:selected="col_dec_selected"
        label="Dec"
        hint="Column corresponding to Dec. coordinate."
        api_hint="ldr.importer.col_dec ="
        :api_hints_enabled="api_hints_enabled"
      ></plugin-select>

      <plugin-select v-if="!col_dec_has_unit"
        :items="col_dec_unit_items.map(i => i.label)"
        :search="true"
        v-model:selected="col_dec_unit_selected"
        label="Dec Unit"
        hint="Unit for Dec. coordinate"
        api_hint="ldr.importer.col_dec_unit ="
        :api_hints_enabled="api_hints_enabled"
      ></plugin-select>

      <plugin-select
        :items="coord_frame_items.map(i => i.label)"
        :search="true"
        v-model:selected="coord_frame_selected"
        label="Coordinate Frame"
        hint="Select the coordinate frame for the sky coordinates."
        api_hint="ldr.importer.coord_frame ="
        :api_hints_enabled="api_hints_enabled"
      ></plugin-select>

      <plugin-select v-if="coord_frame_selected !== 'icrs' && coord_frame_selected !== 'galactic' && coord_frame_selected !== '----'"
        :items="coord_equinox_items.map(i => i.label)"
        :search="true"
        v-model:selected="coord_equinox_selected"
        label="Equinox"
        hint="Equinox for the coordinate frame."
        api_hint="ldr.importer.coord_equinox ="
        :api_hints_enabled="api_hints_enabled"
      ></plugin-select>

      <plugin-select
        :items="col_x_items.map(i => i.label)"
        :search="true"
        v-model:selected="col_x_selected"
        label="X Column"
        hint="Column corresponding to X coordinate."
        api_hint="ldr.importer.col_x ="
        :api_hints_enabled="api_hints_enabled"
      ></plugin-select>

      <plugin-select
        :items="col_y_items.map(i => i.label)"
        :search="true"
        v-model:selected="col_y_selected"
        label="Y Column"
        hint="Column corresponding to Y coordinate."
        api_hint="ldr.importer.col_y ="
        :api_hints_enabled="api_hints_enabled"
      ></plugin-select>

      <j-plugin-section-header>Select Source ID Column</j-plugin-section-header>
      <plugin-select
        :items="col_id_items.map(i => i.label)"
        :search="true"
        v-model:selected="col_id_selected"
        label="Source ID Column"
        hint="Select column to use as source IDs (displayed on mouseover for image/scatter viewers)."
        api_hint="ldr.importer.col_id ="
        :api_hints_enabled="api_hints_enabled"
      />

      <j-plugin-section-header>Select Additional Columns</j-plugin-section-header>
      <plugin-select
        :items="col_other_items.map(i => i.label)"
        :search="true"
        v-model:selected="col_other_selected"
        :multiselect="col_other_multiselect"
        label="Other Columns"
        hint="Select additional columns to load."
        api_hint="ldr.importer.col_other ="
        :api_hints_enabled="api_hints_enabled"
      />

      <plugin-auto-label
      v-model:value="data_label_value"
      :default="data_label_default"
      v-model:auto="data_label_auto"
      :invalid_msg="data_label_invalid_msg"
      label="Catalog label"
      api_hint="ldr.importer.data_label ="
      :api_hints_enabled="api_hints_enabled"
      hint="Label to assign to the catalog."
    ></plugin-auto-label>

      <plugin-viewer-create-new
        :items="viewer_items"
        v-model:selected="viewer_selected"
        :create_new_items="viewer_create_new_items"
        v-model:create_new_selected="viewer_create_new_selected"
        v-model:new_label_value="viewer_label_value"
        :new_label_default="viewer_label_default"
        v-model:new_label_auto="viewer_label_auto"
        :new_label_invalid_msg="viewer_label_invalid_msg"
        :multiselect="viewer_multiselect"
        :show_multiselect_toggle="false"
        label="Viewer"
        api_hint='ldr.importer.viewer = '
        :api_hints_enabled="api_hints_enabled"
        :show_if_single_entry="true"
        hint="Select the viewer to use for the new data entry."
      ></plugin-viewer-create-new>

      <j-loader-banner-messages :items="loader_message_items"></j-loader-banner-messages>

      <loader-import-button
        :spinner="import_spinner"
        :disabled_msg="import_disabled_msg"
        :api_hints_enabled="api_hints_enabled"
        api_hint="ldr.load()"
        :data_label_overwrite="data_label_overwrite"
        @click="import_clicked">
      </loader-import-button>

    </div>

  </v-container>
</template>
