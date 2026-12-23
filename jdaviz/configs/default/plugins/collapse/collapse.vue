<template>
  <j-tray-plugin
    :copy_api_icon="copy_api_icon"
    :config="config"
    plugin_key="Collapse"
    v-model:api_hints_enabled="api_hints_enabled"
    :description="docs_description"
    :link="docs_link || 'https://jdaviz.readthedocs.io/en/'+vdocs+'/'+config+'/plugins.html#collapse'"
    :popout_button="popout_button"
    v-model:scroll_to="scroll_to">

    <plugin-dataset-select
      :items="dataset_items"
      v-model:selected="dataset_selected"
      :show_if_single_entry="false"
      label="Data"
      api_hint="plg.dataset ="
      :api_hints_enabled="api_hints_enabled"
      hint="Select the data set to collapse."
    />

    <plugin-select
      :items="function_items.map(i => i.label)"
      v-model:selected="function_selected"
      label="Function"
      api_hint="plg.function ="
      :api_hints_enabled="api_hints_enabled"
      hint="Function to use in the collapse."
    />

    <plugin-subset-select
      :items="spectral_subset_items"
      v-model:selected="spectral_subset_selected"
      :has_subregions="spectral_subset_selected_has_subregions"
      :show_if_single_entry="true"
      has_subregions_warning="The selected selected subset has subregions, the entire range will be used, ignoring any gaps."
      label="Spectral region"
      api_hint="plg.spectral_subset ="
      :api_hints_enabled="api_hints_enabled"
      hint="Select spectral region to apply the collapse."
    />

    <plugin-add-results
      v-model:label="results_label"
      :label_default="results_label_default"
      v-model:label_auto="results_label_auto"
      :label_invalid_msg="results_label_invalid_msg"
      :label_overwrite="results_label_overwrite"
      label_hint="Label for the collapsed cube"
      :add_to_viewer_items="add_to_viewer_items"
      v-model:add_to_viewer_selected="add_to_viewer_selected"      :add_to_viewer_create_new_items="add_to_viewer_create_new_items"
      v-model:add_to_viewer_create_new_selected="add_to_viewer_create_new_selected"
      v-model:add_to_viewer_label_value="add_to_viewer_label_value"
      :add_to_viewer_label_default="add_to_viewer_label_default"
      v-model:add_to_viewer_label_auto="add_to_viewer_label_auto"
      :add_to_viewer_label_invalid_msg="add_to_viewer_label_invalid_msg"      action_label="Collapse"
      action_tooltip="Collapse data"
      :action_spinner="spinner"
      add_results_api_hint='plg.add_results'
      action_api_hint='plg.collapse(add_data=True)'
      :api_hints_enabled="api_hints_enabled"
      @click:action="collapse"
    ></plugin-add-results>
  </j-tray-plugin>
</template>
