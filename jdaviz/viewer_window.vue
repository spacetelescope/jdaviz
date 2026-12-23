<template>
  <div ref="top" class="jdaviz-viewer-window" style="width: 100%; height: 100%; overflow: hidden; position: relative;">
    <div class="jdaviz-viewer-toolbar-container">
      <v-overlay
        v-if="viewer_destroyed"
        absolute
        opacity="0.85"
      >
        <v-alert color="error">This viewer has been closed at the app-level and this instance is no longer connected or functional.</v-alert>
      </v-overlay>
      <j-flex-row style="background-color: #205f76; margin: 0px; flex-wrap: nowrap" class="jdaviz-viewer-toolbar">
        <j-tooltip v-if="config !== 'deconfigged'" tooltipcontent="data-menu is now opened by clicking on the legend in the top-right of the viewer">
          <v-btn
            variant="text"
            color="white"
            rounded="0"
            icon
            style="height: 42px; width: 42px"
            @click="$emit('call-viewer-method', {'id': id, 'method': '_deprecated_data_menu'})"
            >
            <v-icon>mdi-format-list-bulleted-square</v-icon>
          </v-btn>
        </j-tooltip>

        <v-toolbar-items v-if="reference === 'table-viewer'">
          <j-tooltip tipid='table-prev'>
            <v-btn icon @click="$emit('call-viewer-method', {'id': id, 'method': 'prev_row'})" color="white">
              <v-icon>mdi-arrow-up-bold</v-icon>
            </v-btn>
          </j-tooltip>
          <j-tooltip tipid='table-next'>
            <v-btn icon @click="$emit('call-viewer-method', {'id': id, 'method': 'next_row'})" color="white">
              <v-icon>mdi-arrow-down-bold</v-icon>
            </v-btn>
          </j-tooltip>
        </v-toolbar-items>
        <j-play-pause-widget v-if="reference == 'table-viewer'" @event="$emit('call-viewer-method', {'id': id, 'method': 'next_row'})"></j-play-pause-widget>
        <j-tooltip v-if="focus_mode && coords_info_widget" tipid='coords-info-cycle'>
          <v-btn variant="text" color="white" rounded="0" icon @click="cycle_coords_dataset()" style="height: 42px; width: 42px; min-width: 42px; padding: 0; display: flex; align-items: center; justify-content: center;">
            <j-layer-viewer-icon :icon="coords_info_has_data ? coords_info_icon : coords_info_dataset_icon" color="white" :icon_size="20" :prevent_invert_if_dark="true"></j-layer-viewer-icon>
          </v-btn>
        </j-tooltip>
        <div class="jdaviz-table-edit-bar-target" style="flex: 1 1 0; min-width: 0;"></div>
        <jupyter-widget v-if="toolbar_widget" class='jdaviz-nested-toolbar' :widget="toolbar_widget" :key="toolbar_widget"></jupyter-widget>
      </j-flex-row>
    </div>

    <v-card class="jdaviz-viewer-figure-container" tile flat style="width: 100%; height: calc(100% - 42px); overflow: hidden;"
      @mousemove="onFigureMouseMove"
      @mouseleave="onFigureMouseLeave"
    >
      <jupyter-widget :widget="popout_button" style="display: none;"></jupyter-widget>
      <jupyter-widget v-if="data_menu_widget" :widget="data_menu_widget" :key="data_menu_widget"></jupyter-widget>
      <jupyter-widget
        v-if="figure_widget"
        :widget="figure_widget"
        :key="figure_widget"
        :ref="'figure-widget-'+id"
        style="width: 100%; height: 100%; overflow: hidden;"
      ></jupyter-widget>
    </v-card>
    <div v-if="focus_mode && coords_info_widget && coords_info_has_data && mouseOverFigure" :style="floatStyle">
      <v-card dark color="#205f76" style="padding: 6px 10px; opacity: 0.92;">
        <jupyter-widget :widget="coords_info_widget"></jupyter-widget>
      </v-card>
    </div>
  </div>
</template>

<script>
export default {
  data() {
    return {
      mouseX: 0,
      mouseY: 0,
      mouseOverFigure: false,
    };
  },
  computed: {
    floatStyle() {
      const approxW = 380;
      const approxH = 72;
      const container = this.$refs.top;
      const cw = container ? container.offsetWidth : 800;
      const ch = container ? container.offsetHeight : 600;
      const placeLeft = this.mouseX + 20 + approxW > cw;
      const placeAbove = this.mouseY + 20 + approxH > ch;
      return {
        position: 'absolute',
        left: (placeLeft ? this.mouseX - approxW - 4 : this.mouseX + 16) + 'px',
        top: (placeAbove ? this.mouseY - approxH - 8 : this.mouseY + 16) + 'px',
        zIndex: 10,
        pointerEvents: 'none',
      };
    },
  },
  mounted() {
    this.ensureFullHeightChain();
  },
  methods: {
    onFigureMouseMove(e) {
      // Suppress all mousemove re-renders while a toolbar override is active.
      // window._jdaviz_override_mode is set synchronously by toolbar_nested.vue
      // (zero latency); this.tool_override_mode is the async traitlet fallback.
      if (window._jdaviz_override_mode || this.tool_override_mode) return;
      this.mouseOverFigure = true;
      const rect = this.$refs.top.getBoundingClientRect();
      this.mouseX = e.clientX - rect.left;
      this.mouseY = e.clientY - rect.top;
    },
    onFigureMouseLeave() {
      // Also suppress mouseleave: this fires when the mouse moves from the
      // figure card into the dropdown overlay (which is outside the card DOM),
      // and would otherwise trigger a viewer_window.vue re-render.
      if (window._jdaviz_override_mode || this.tool_override_mode) return;
      this.mouseOverFigure = false;
    },
    ensureFullHeightChain() {
      const popoutSelector = ".jupyter-widgets-popout-container";
      const sidecarSelector = ".jp-LinkedOutputView .lm-Panel";
      const inlineSelector = ".widget-box"

      const topElement = this.$refs.top;
      const fullHeightTarget = topElement.closest(sidecarSelector) || topElement.closest(popoutSelector) || topElement.closest(inlineSelector);
      const fullWidthTarget = topElement.closest(".lm-Widget");

      let el = topElement.parentElement;
      /* timeout needed because the style of .lm-Widget is overwritten otherwise */
      setTimeout(() => {
        while (fullHeightTarget && el && el !== fullHeightTarget) {
          el.style.height = '100%';
          el = el.parentElement;
        }
        // Set width only on the first ancestor with class .lm-Widget
        if (fullWidthTarget) {
          fullWidthTarget.style.width = '100%';
        }
      }, 0);
    }
  },
}
</script>

<style>
.jdaviz-viewer-window:has(.jdaviz-table-edit-bar-target .glue-edit-bar) {
  display: flex;
  flex-direction: column;
}

.jdaviz-viewer-window:has(.jdaviz-table-edit-bar-target .glue-edit-bar) .jdaviz-viewer-toolbar {
  flex-wrap: wrap !important;
  align-items: center;
  justify-content: flex-end;
}

.jdaviz-table-edit-bar-target:has(.glue-edit-bar) {
  flex-basis: 180px !important;
}

.jdaviz-viewer-toolbar:has(.glue-edit-bar) .jdaviz-nested-toolbar {
  display: contents !important;
}

.jdaviz-viewer-toolbar:has(.glue-edit-bar) .toolbar-nested-tools,
.jdaviz-viewer-toolbar:has(.glue-edit-bar) .custom-toolbar-mode-toggle {
  height: 42px;
}

.jdaviz-viewer-window:has(.jdaviz-table-edit-bar-target .glue-edit-bar) .jdaviz-viewer-figure-container {
  flex: 1 1 0;
  height: auto !important;
  min-height: 0;
}
</style>