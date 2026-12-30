<template>
  <div
    :class="['glue-table-container', scrollable && 'glue-table-container--scrollable']"
    :style="scrollable && height != null && `height: ${height}`"
  >
    <!-- Cell display/edit bar (always visible) -->
    <teleport :to="editBarTarget || 'body'" :disabled="!editBarTarget">
      <div class="glue-edit-bar elevation-1">
        <div class="edit-bar-cell-ref">
          <v-icon small class="mr-1">{{ selectedCell ? (selectedCell.editable ? 'mdi-table-edit' : 'mdi-table-eye') : 'mdi-table' }}</v-icon>
          <span class="edit-bar-label">{{ selectedCell ? selectedCell.column + ' [' + selectedCell.row + ']' : 'Click a cell to view' }}</span>
        </div>
        <div class="edit-bar-input-container" v-if="selectedCell && selectedCell.editable">
          <v-text-field
            ref="editInput"
            v-model="editValue"
            class="edit-bar-input"
            dense
            hide-details
            single-line
            outlined
            :readonly="!selectedCell || !selectedCell.editable"
            :placeholder="selectedCell ? '' : 'Select a cell...'"
            @keyup.enter="commitEdit"
            @keyup.escape="cancelEdit"
          ></v-text-field>
        </div>
        <div class="edit-bar-readonly-container" v-else>
          <span>
            {{ selectedCell ? editValue : '' }}
          </span>
        </div>

        <div class="edit-bar-actions" v-if="selectedCell && selectedCell.editable">
          <v-btn
            icon
            small
            class="edit-bar-action edit-bar-action--cancel"
            @click="cancelEdit"
            title="Cancel (Escape)"
          >
            <v-icon small>mdi-close</v-icon>
          </v-btn>
          <v-btn
            icon
            small
            class="edit-bar-action edit-bar-action--confirm"
            @click="commitEdit"
            title="Confirm and move to next row (Enter)"
          >
            <v-icon small>mdi-check</v-icon>
          </v-btn>

        </div>
      </div>
    </teleport>

    <v-slide-x-transition appear>
      <v-data-table-server
        density="compact"
        :headers="[...headers]"
        :items="items"
        :items-per-page-options="[10, 20, 25, 50, 100]"
        :page="options.page"
        :items-per-page="options.itemsPerPage"
        :sort-by="tableSortBy"
        :items-length="total_length"
        @update:options="onOptionsUpdate"
        :class="['elevation-1', 'glue-data-table', scrollable && 'glue-data-table--scrollable']"
      >
      <template v-slot:headers>
          <tr>
            <th :style="'padding: 0 10px; width: '+Math.max(1, Math.ceil(Math.log10(total_length)))*20+'px'">#</th>
            <th style="padding: 0 1px; width: 30px" v-if="selection_enabled">
              <v-btn icon color="primary" text small @click="toggle_select_all">
                <v-icon>{{ all_selected ? 'check_box' : (checked.length > 0 ? 'indeterminate_check_box' : 'check_box_outline_blank') }}</v-icon>
              </v-btn>
            </th>
            <th style="padding: 0 1px" v-for="(header, index) in headers_selections" :key="header.text">
              <v-icon style="padding: 0 1px" :key="index" :color="selection_colors[index]">mdi-circle</v-icon>
            </th>
            <th v-for="header in headers"
                :key="header.text"
                @click="onHeaderClick(header.value)"
                @mouseenter="hoverHeader = header.value"
                @mouseleave="hoverHeader = null"
                style="cursor: pointer; user-select: none; padding: 0 8px; white-space: nowrap; position: relative;"
                :style="[editingHeader === header.value ? {minWidth: header.value === headers[headers.length - 1].value ? '96px' : '72px'} : {}, header.value === headers[headers.length - 1].value ? {paddingRight: '32px'} : {}]"
            >
              <div style="display:flex;flex-direction:column;align-items:center;gap:0;">
                <v-icon size="x-small" v-if="header.toggleable_sync" @click.stop="toggle_column_sync({column: header.value})" style="cursor:pointer;" :title="header.synced ? 'Synced (click to disable row-link sync)' : 'Not synced (click to enable row-link sync)'">{{ header.synced ? 'mdi-link' : 'mdi-link-off' }}</v-icon>
                <div>
                  {{ header.text }}
                  <v-icon v-if="options.sortBy && options.sortBy[0] === header.value">
                    {{ options.sortDesc && options.sortDesc[0] ? 'arrow_drop_down' : 'arrow_drop_up' }}
                  </v-icon>
                  <v-icon size="x-small" v-if="hoverHeader === header.value && editingHeader !== header.value && header.renameable" @click.stop="enterHeaderRename(header.value)" style="cursor:pointer;margin-left:2px" title="Rename column">mdi-pencil</v-icon>
                  <v-icon size="x-small" v-if="hoverHeader === header.value && editingHeader !== header.value && header.removable" @click.stop="enterHeaderRemove(header.value)" style="cursor:pointer" title="Delete column">mdi-delete</v-icon>
                </div>
              </div>

              <!-- Rename mode: fills the th (min-width ensures it fits) -->
              <span v-if="editingHeader === header.value && headerMode === 'rename'" @click.stop :class="['glue-header-edit-overlay', 'glue-header-edit-overlay--rename', header.value === headers[headers.length - 1].value && 'glue-header-edit-overlay--last-column']"><input :data-header="header.value" v-model="headerEditValue" @keyup.enter.stop="acceptHeader(header.value)" @keyup.escape.stop="cancelHeader()" @click.stop class="glue-header-edit-input"/><v-icon size="x-small" class="glue-header-edit-action" @click.stop="cancelHeader()" title="Cancel (Esc)">mdi-close</v-icon><v-icon size="x-small" class="glue-header-edit-action" @click.stop="acceptHeader(header.value)" title="Accept (Enter)">mdi-check</v-icon></span>

              <!-- Delete confirmation: fills the th (min-width ensures it fits) -->
              <span v-if="editingHeader === header.value && headerMode === 'remove'" @click.stop :class="['glue-header-edit-overlay', 'glue-header-edit-overlay--remove', header.value === headers[headers.length - 1].value && 'glue-header-edit-overlay--last-column']"><v-icon size="x-small">mdi-alert</v-icon><span>Remove '{{ header.text }}'?</span><v-icon size="x-small" class="glue-header-edit-action" @click.stop="cancelHeader()" title="Cancel">mdi-close</v-icon><v-icon size="x-small" class="glue-header-edit-action" @click.stop="deleteHeader(header.value)" title="Confirm delete">mdi-delete</v-icon></span>
            </th>
          </tr>
      </template>
      <template v-slot:item="props">
        <tr @click="on_row_clicked(props.item.__row__)" :class="{'highlightedRow': props.item.__row__ === highlighted}">
          <td style="padding: 0 10px" class="text-left">
            <i>{{ props.item.__row__ }}</i>
          </td>
          <td style="padding: 0 1px" class="text-left" v-if="selection_enabled">
            <v-checkbox
              hide-details style="margin-top: 0; padding-top: 0"
              :model-value="checked.indexOf(props.item.__row__) != -1"
              :key="props.item.__row__"
              @update:modelValue="(value) => select({checked: value, row: props.item.__row__})"
            />
          </td>
          <td style="padding: 0 1px" :key="header.text" v-for="(header, index) in headers_selections">
            <v-fade-transition leave-absolute>
              <v-icon
                v-if="props.item[header.value]"
                v-model="props.item[header.value]"
                :color="selection_colors[index]"
              >mdi-circle</v-icon>
            </v-fade-transition>
          </td>
          <td v-for="header in headers"
              :key="header.text"
              class="text-truncate text-no-wrap glue-selectable-cell"
              :class="{'glue-cell-selected': isSelected(props.item.__row__, header.value)}"
              :title="props.item[header.value]"
              @click.stop="selectCell(props.item.__row__, header.value, props.item[header.value], header.editable)"
          >{{ props.item[header.value] }}</td>
        </tr>
      </template>
      </v-data-table-server>
    </v-slide-x-transition>
  </div>
</template>

<script>
module.exports = {
  data: function() {
    return {
      selectedCell: null,  // { row: number, column: string, editable: boolean }
      editBarTarget: null,
      editValue: '',
      hoverHeader: null,    // column value currently being hovered
      editingHeader: null,  // column value currently in rename/remove mode
      headerMode: null,     // 'rename' | 'remove' | null
      headerEditValue: ''   // live text in the rename input
    };
  },
  mounted() {
    const findTarget = () => {
      if (!this.$el.isConnected) return;
      const viewer = this.$el.closest('.jdaviz-viewer-window');
      this.editBarTarget = viewer ? viewer.querySelector('.jdaviz-table-edit-bar-target') : null;
      if (this._editBarObserver) {
        this._editBarObserver.disconnect();
        this._editBarObserver = null;
      }
    };
    if (this.$el.isConnected) {
      findTarget();
    } else {
      this._editBarObserver = new MutationObserver(findTarget);
      this._editBarObserver.observe(document.documentElement, { childList: true, subtree: true });
    }
  },
  beforeUnmount() {
    if (this._editBarObserver) this._editBarObserver.disconnect();
  },
  computed: {
    tableSortBy() {
      // Python sorts the full dataset using the legacy parallel-array format.
      const sortBy = Array.isArray(this.options.sortBy) ? this.options.sortBy : [];
      const sortDesc = Array.isArray(this.options.sortDesc) ? this.options.sortDesc : [];
      return sortBy.map((key, index) => ({
        key,
        order: sortDesc[index] ? 'desc' : 'asc'
      }));
    }
  },
  methods: {
    onOptionsUpdate(vuetifyOpts) {
      // Propagate page/itemsPerPage changes to Python; sort is handled by sort_column
      const newPage = vuetifyOpts.page;
      const newIpp = vuetifyOpts.itemsPerPage;
      if (newPage !== this.options.page || newIpp !== this.options.itemsPerPage) {
        this.options = { ...this.options, page: newPage, itemsPerPage: newIpp };
      }
    },
    // ---- header editing ----
    onHeaderClick(column) {
      if (this.editingHeader === null) { this.sort_column(column); }
    },
    enterHeaderRename(column) {
      const header = this.headers.find(h => h.value === column);
      this.headerEditValue = header ? header.text : column;
      this.editingHeader = column;
      this.headerMode = 'rename';
      this.$nextTick(() => {
        const input = this.$el.querySelector(`input[data-header="${column}"]`);
        if (input) { input.focus(); input.select(); }
      });
    },
    enterHeaderRemove(column) {
      this.editingHeader = column;
      this.headerMode = 'remove';
    },
    acceptHeader(column) {
      const newName = this.headerEditValue.trim();
      this.editingHeader = null;
      this.headerMode = null;
      this.headerEditValue = '';
      if (newName && newName !== column) {
        this.rename_column({ column, newName });
      }
    },
    cancelHeader() {
      this.editingHeader = null;
      this.headerMode = null;
      this.headerEditValue = '';
    },
    deleteHeader(column) {
      this.editingHeader = null;
      this.headerMode = null;
      this.headerEditValue = '';
      this.remove_column({ column });
    },
    // ---- cell editing ----
    toggleSort(column) {
      this.sort_column(column);
    },
    selectCell(row, column, currentValue, editable) {
      this.selectedCell = { row: row, column: column, editable: editable };
      this.editValue = currentValue !== null && currentValue !== undefined ? String(currentValue) : '';
      // Focus the edit input after Vue updates the DOM (only if editable)
      if (editable) {
        this.$nextTick(() => {
          if (this.$refs.editInput) {
            this.$refs.editInput.focus();
          }
        });
      }
    },
    cancelEdit() {
      this.selectedCell = null;
      this.editValue = '';
    },
    commitEdit() {
      if (this.selectedCell && this.selectedCell.editable) {
        const currentColumn = this.selectedCell.column;
        const currentRow = this.selectedCell.row;
        const isEditable = this.selectedCell.editable;
        // Commit the edit
        this.cell_edited({
          row: currentRow,
          column: currentColumn,
          value: this.editValue
        });
        // Move to the next row in the same column
        const nextRow = currentRow + 1;
        if (nextRow < this.total_length) {
          // Find the current value for the next cell
          const nextItem = this.items.find(item => item.__row__ === nextRow);
          if (nextItem) {
            this.selectCell(nextRow, currentColumn, nextItem[currentColumn], isEditable);
          } else {
            // Next row might not be in current page, just clear selection
            this.selectedCell = null;
            this.editValue = '';
          }
        } else {
          // No more rows, clear selection
          this.selectedCell = null;
          this.editValue = '';
        }
      }
    },
    isSelected(row, column) {
      return this.selectedCell !== null &&
             this.selectedCell.row === row &&
             this.selectedCell.column === column;
    }
  }
}
</script>

<style id="glue_table">
/* Table container */
.glue-table-container {
  display: flex;
  flex-direction: column;
}

/* Edit bar (Excel-style formula bar) */
.glue-edit-bar {
  display: flex;
  align-items: center;
  padding: 2px 6px;
  margin-right: 30px;
  background-color: #205f76 !important;
  border: 1px solid #205f76;
  border-bottom: none;
  border-radius: 0px;
  gap: 6px;
  color: white;
}

.jdaviz-table-edit-bar-target .glue-edit-bar {
  box-sizing: border-box;
  height: 42px;
  margin-right: 0;
  min-width: 0;
}

.jdaviz-table-edit-bar-target .edit-bar-cell-ref {
  flex: 0 1 auto;
  min-width: 0;
  max-width: 50%;
  overflow: hidden;
}

.jdaviz-table-edit-bar-target .edit-bar-label {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.edit-bar-cell-ref {
  display: flex;
  align-items: center;
  padding: 1px 6px;
  background-color: #205f76 !important;
  border: 1px solid rgba(255, 255, 255, 0.6);
  border-radius: 4px 0px 0px 4px;
  min-width: 120px;
  font-size: 12px;
  color: white;
}

.glue-edit-bar .v-icon {
  color: white;
}

.edit-bar-label {
  font-family: monospace;
  font-weight: 500;
}

.edit-bar-input-container {
  flex: 1;
  min-width: 0;
}

.edit-bar-readonly-container {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.edit-bar-input {
  margin: 0;
  padding: 0;
}

.edit-bar-input .v-input__slot {
  min-height: 24px !important;
  background-color: #194f63 !important;
}

.edit-bar-input .v-field,
.edit-bar-input .v-field__overlay {
  background-color: #194f63 !important;
}

.edit-bar-input input {
  color: white !important;
  caret-color: white !important;
}

.edit-bar-input input::placeholder {
  color: rgba(255, 255, 255, 0.7) !important;
  opacity: 1 !important;
}

.edit-bar-input .v-field {
  --v-input-control-height: 24px;
  --v-field-input-padding-top: 0px;
  --v-field-input-padding-bottom: 0px;
  font-size: 12px;
}

.edit-bar-input .v-field__input {
  min-height: 24px !important;
  padding-top: 0;
  padding-bottom: 0;
}

.edit-bar-actions .v-btn {
  height: 24px !important;
  width: 24px !important;
}

.edit-bar-action {
  color: rgba(227, 242, 253, 0.9) !important;
  background-color: rgba(255, 255, 255, 0.18) !important;
  border-radius: 4px;
}

.edit-bar-action .v-icon {
  color: inherit !important;
  transition: color 120ms ease-in-out;
}

.edit-bar-action:hover,
.edit-bar-action:hover .v-icon {
  color: white !important;
}

.edit-bar-action .v-btn__overlay {
  opacity: 0 !important;
}

.edit-bar-actions {
  display: flex;
  gap: 4px;
}

.highlightedRow {
    background-color: #E3F2FD;
}

.glue-data-table {
  min-height: 250px;
}

.glue-data-table .v-data-table__wrapper {
  overflow-x: auto;
}

.glue-data-table table {
  table-layout: auto;
}

.glue-data-table th,
.glue-data-table td {
  white-space: nowrap;
  max-width: 300px;
  overflow: hidden;
  text-overflow: ellipsis;
}

/* Scrollable: fill the available height, scroll the rows, and keep the edit bar
   and paging footer pinned so they never get clipped in short viewers. */
.glue-table-container--scrollable {
  height: 100%;
  min-height: 0;
  overflow: hidden;
}

.glue-table-container--scrollable > .glue-edit-bar {
  flex: 0 0 auto;
}

.glue-data-table.glue-data-table--scrollable {
  flex: 1 1 auto;
  min-height: 0;
  display: flex;
  flex-direction: column;
  overflow: hidden;
}

.glue-data-table--scrollable .v-table__wrapper,
.glue-data-table--scrollable .v-data-table__wrapper {
  flex: 1 1 auto;
  min-height: 0;
  overflow-y: auto;
}

.glue-data-table--scrollable .v-data-table-footer,
.glue-data-table--scrollable .v-data-footer {
  flex: 0 0 auto;
}

/* Compact paging footer */
.glue-data-table .v-data-table-footer {
  padding: 0 4px;
  font-size: 12px;
}

.glue-data-table .v-data-table-footer__items-per-page .v-field {
  --v-input-control-height: 24px;
  --v-field-input-padding-top: 0px;
  --v-field-input-padding-bottom: 0px;
  font-size: 12px;
}

.glue-data-table .v-data-table-footer__items-per-page .v-field__input,
.glue-data-table .v-data-table-footer__items-per-page .v-field__append-inner {
  min-height: 24px;
  padding-top: 0;
  padding-bottom: 0;
  align-items: center;
}

.glue-data-table .v-data-table-footer .v-btn {
  height: 24px !important;
  width: 24px !important;
}

/* Match the toolbar treatment for the table header, edit bar, and paging footer. */
.glue-data-table thead,
.glue-data-table thead tr,
.glue-data-table thead th,
.glue-data-table .v-data-table-footer,
.glue-data-table .v-data-footer {
  background-color: #205f76 !important;
  color: white !important;
}

.glue-data-table thead th,
.glue-data-table thead th .v-icon,
.glue-data-table .v-data-table-footer,
.glue-data-table .v-data-footer,
.glue-data-table .v-data-table-footer .v-icon,
.glue-data-table .v-data-footer .v-icon,
.glue-data-table .v-data-table-footer .v-btn,
.glue-data-table .v-data-footer .v-btn {
  color: white !important;
}

.glue-data-table .v-data-table-footer .v-field,
.glue-data-table .v-data-table-footer .v-field__overlay,
.glue-data-table .v-data-footer .v-field,
.glue-data-table .v-data-footer .v-field__overlay {
  background-color: #205f76 !important;
}

.glue-data-table .v-data-table-footer .v-field__input,
.glue-data-table .v-data-table-footer .v-select__selection-text,
.glue-data-table .v-data-footer .v-field__input,
.glue-data-table .v-data-footer .v-select__selection-text {
  color: white !important;
}

.glue-data-table--scrollable thead > tr {
  position: sticky;
  top: 0;
  /* Keep row checkboxes and their icons behind the sticky header. */
  z-index: 2;
}

.glue-data-table--scrollable .v-data-table__wrapper,
.glue-data-table--scrollable .v-data-table__wrapper > table,
.glue-data-table--scrollable .v-data-table__wrapper > table thead,
.glue-data-table--scrollable .v-data-table__wrapper > table thead *
{
  background-color: inherit;
}

/* Support both Vuetify wrapper versions when layering the table header. */
.glue-data-table--scrollable thead {
  position: relative;
  z-index: 1;
}

/* Selectable cell styles */
.glue-selectable-cell {
  cursor: pointer;
}

.glue-selectable-cell:hover {
  background-color: #f5f5f5;
}

.theme--dark .glue-selectable-cell:hover,
.v-theme--dark .glue-selectable-cell:hover {
  /* light hover background leaves white dark-mode text illegible */
  background-color: #616161;
}

/* Visual cue for selected cell */
.glue-cell-selected {
  background-color: #E3F2FD !important;
  box-shadow: inset 0 0 0 2px #1976D2;
}

.theme--dark .glue-cell-selected,
.v-theme--dark .glue-cell-selected {
  /* light blue selection background renders white dark-mode text illegible */
  background-color: #4A6572 !important;
}

/* ---- Column header rename / delete styles ---- */
.glue-header-edit-overlay {
  position: absolute;
  inset: 0;
  z-index: 1;
  box-sizing: border-box;
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 0 4px;
  background: #205f76;
  color: white;
  font-size: 11px;
  overflow: hidden;
  white-space: nowrap;
}

.glue-header-edit-overlay--last-column {
  padding-right: 32px;
}

.glue-header-edit-overlay--remove > span {
  flex: 1 1 auto;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
}

.glue-header-edit-action,
.glue-header-edit-overlay--remove > .v-icon {
  color: white !important;
  cursor: pointer;
  border-radius: 3px;
}

.glue-header-edit-action:hover {
  background-color: rgba(255, 255, 255, 0.18);
}

.glue-header-edit-input {
  flex: 1 1 110px;
  min-width: 0;
  font-size: 12px;
  border: 1px solid #90CAF9;
  border-radius: 3px;
  padding: 1px 5px;
  width: 110px;
  outline: none;
  vertical-align: middle;
  background: #fff;
  color: #222;
}

.glue-header-edit-input:focus {
  border-color: #1976D2;
  box-shadow: 0 0 0 2px rgba(25, 118, 210, 0.2);
}
</style>
