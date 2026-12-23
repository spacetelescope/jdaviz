<template>
  <div>
    <plugin-viewer-select
      :items="viewer_items"
      :selected="viewer_selected"
      @update:selected="$emit('update:viewer_selected', $event)"
      :show_if_single_entry="false"
      label="Viewer"
      api_hint="ldr.viewer ="
      :api_hints_enabled="api_hints_enabled"
      hint="Select a viewer to retrieve center coordinates."
    />
    <plugin-switch
      :value="coord_follow_viewer_pan"
      @update:value="$emit('update:coord_follow_viewer_pan', $event)"
      label="Follow Viewer Center"
      api_hint="ldr.coord_follow_viewer_pan ="
      :api_hints_enabled="api_hints_enabled"
      class="mb-n2"
      hide-details
    />
    <div class="text-medium-emphasis text-body-2">{{ source }}</div>
    <div class="v-messages mt-1">
      Automatically adjust coordinates as the viewer pans and zooms.
    </div>
    <plugin-switch
      :value="radius_sync_with_viewer_fov"
      @update:value="$emit('update:radius_sync_with_viewer_fov', $event)"
      label="Sync Radius with FOV"
      api_hint="ldr.radius_sync_with_viewer_fov ="
      :api_hints_enabled="api_hints_enabled"
      class="mb-n2"
      hide-details
    />
    <div v-if="viewer_fov_error" class="text-error">{{ viewer_fov_error }}</div>
    <div v-else class="text-medium-emphasis text-body-2">{{ viewer_fov_radius_value }}</div>
    <div class="v-messages mt-1 mb-2">
      Use the angular distance from the viewer center to its farthest corner as the search radius.
    </div>
  </div>
</template>

<script>
export default {
  props: ['viewer_items', 'viewer_selected', 'coord_follow_viewer_pan', 'source',
          'radius_sync_with_viewer_fov', 'viewer_fov_radius_value', 'viewer_fov_error',
          'api_hints_enabled']
};
</script>
