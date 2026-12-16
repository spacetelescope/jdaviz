<template>
  <v-container
    class="tray-plugin"
    style="padding-left: 24px; padding-right: 24px; padding-top: 12px" >
    <j-flex-row align="center">
      <div style="width: calc(100% - 88px)">
        <j-docs-link :link="link">{{ description }}</j-docs-link>
      </div>

      <div style="display: flex; align-items: center; position: relative; width: 52px; margin-right: 4px">
        <j-tooltip :tooltipcontent="copied_api ? 'Copied API script' : 'Copy API script'">
          <v-btn
            icon
            variant="text"
            density="compact"
            aria-label="Copy API script"
            style="width: 32px; height: 32px; min-width: 32px; min-height: 32px; padding: 0"
            @click="copyApi"
          >
            <img v-if="!copied_api" :src="copy_api_icon" width="20" class="invert-if-dark"/>
            <v-icon v-else color="success">mdi-check</v-icon>
          </v-btn>
        </j-tooltip>
        <v-menu location="bottom end" :close-on-content-click="false">
          <template v-slot:activator="{ props }">
            <v-btn
              v-bind="props"
              icon
              variant="text"
              density="compact"
              aria-label="Show API snippet"
              style="width: 18px; height: 32px; min-width: 20px; min-height: 32px; padding: 0; border-radius: 0; margin-left: -4px"
            >
              <v-icon size="18">mdi-chevron-down</v-icon>
            </v-btn>
          </template>
          <v-list density="compact" style="width: 320px; max-width: 90vw; padding: 0 16px; background: #f2f2f2; color: #242424">
            <div style="padding: 16px 0">
              <p style="margin-bottom: 8px">
                Copy and paste this Python code into a notebook cell to reproduce the current state of this plugin.
              </p>
              <div style="position: relative">
                <textarea
                  :value="api_snippet"
                  readonly
                  aria-label="API snippet"
                  style="display: block; width: 100%; min-height: 100px; padding: 12px 44px 12px 12px; border: 1px solid #777; border-radius: 4px; box-sizing: border-box; resize: vertical; font-family: monospace"
                ></textarea>
                <div style="position: absolute; top: 4px; right: 4px">
                  <j-tooltip :tooltipcontent="copied_api ? 'Copied API script' : 'Copy API script'">
                    <v-btn
                      icon
                      variant="text"
                      density="compact"
                      aria-label="Copy API script"
                      style="width: 18px; height: 18px; min-width: 18px; min-height: 18px; padding: 0"
                      @click="copyApi"
                    >
                      <img v-if="!copied_api" :src="copy_api_icon" width="14"/>
                      <v-icon v-else color="success">mdi-check</v-icon>
                    </v-btn>
                  </j-tooltip>
                </div>
              </div>
            </div>
          </v-list>
        </v-menu>
      </div>

      <div style="width: 32px">
        <j-plugin-popout :popout_button="popout_button"></j-plugin-popout>
      </div>
    </j-flex-row>

    <j-flex-row v-if="isDisabled()">
      <span> {{ getDisabledMsg() }}</span>
    </j-flex-row>
    <div v-else>
      <j-flex-row v-if="uses_active_status && keep_active !== undefined" style="padding-bottom: 24px">
        <!-- TODO: update:keep_active is not working!!! -->
        <plugin-switch
          :value="keep_active"
          @update:value="$emit('update:keep_active', $event)"
          label="Keep active"
          api_hint="plg.keep_active = "
          :api_hints_enabled="api_hints_enabled"
          hint="Consider plugin active (showing any previews and enabling all keypress events) even when not opened"
        />
      </j-flex-row>

      <slot></slot>
    </div>
  </v-container>
</template>

<script>
export default {
  props: ['config', 'plugin_key', 'irrelevant_msg', 'disabled_msg', 'description',
          'api_hints_enabled', 'link', 'popout_button', 'copy_api_icon',
          'uses_active_status', 'keep_active', 'scroll_to'],
  data() {
    return {
      copied_api: false,
      api_snippet: 'API snippet here',
    }
  },
  methods: {
    copyApi() {
      navigator.clipboard.writeText(this.api_snippet).then(() => {
        this.copied_api = true;
        setTimeout(() => { this.copied_api = false; }, 1500);
      });
    },
    boolToString(b) {
      if (b) {
        return 'True'
      } else {
        return 'False'
      }
    },
    isDisabled() {
      return this.getDisabledMsg().length > 0
    },
    getDisabledMsg() {
      return this.irrelevant_msg || this.disabled_msg || ''
    },
    sendPing(recursive) {
      if (!this.$el.isConnected) {
        return
      }
      if (!document.hidden) {
        this.$emit('plugin-ping', Date.now())
      }
      if (this.scroll_to) {
        this.$emit('update:scroll_to', false)
        this.$el.scrollIntoView({behavior: "smooth", block: "nearest", inline: "start"});
      }
      if (!recursive) {
        return
      }
      setTimeout(() => {
        this.sendPing(true)
      }, 200)  // ms
    },
    checkNotebookContext() {
      // copied from app.vue
      this.notebook_context = document.getElementById("ipython-main-app")
        || document.querySelector('.jp-LabShell')
        || document.querySelector(".lm-Widget#main"); /* Notebook 7 */
      return this.notebook_context;
    },
  },
  mounted() {
    this.sendPing(true);
    document.addEventListener("visibilitychange", () => {
      if (!document.hidden) {
        this.sendPing(false)
      }
    });
  },
};
</script>

<style scoped>
  .row {
    margin-bottom: 12px !important;
  }

  .row-min-bottom-padding {
    margin-bottom: 4px !important;
  }

  .row-no-outside-padding .col:first-of-type {
    padding-left: 0px !important;
  }

  .row-no-vertical-padding-margin {
    padding-top: 0px !important;
    padding-bottom: 0px !important;
    margin-bottom: 0px !important;
    margin-top: 0px !important;
  }

  .row-no-outside-padding .col:last-of-type {
    padding-right: 0px !important;
  }

  .row-no-padding > .col {
    padding-left: 0px !important;
    padding-right: 0px !important;
  }

  .v-expansion-panel-title {
    /* tighten default padding on any sub expansion headers */
    padding: 6px !important;
  }

  .v-expansion-panel-title .row {
    /* override margin from above and replace with equal top and bottom margins
    for the text in the panel header */
    margin-top: 2px !important;
    margin-bottom: 2px !important;
  }
</style>
