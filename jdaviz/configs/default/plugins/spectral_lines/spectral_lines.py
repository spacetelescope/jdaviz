import numpy as np
from glue.core.component import Component
from glue.core.message import (ComponentsChangedMessage, DataCollectionAddMessage,
                               DataCollectionDeleteMessage, NumericalDataChangedMessage)
from traitlets import Float, Int, List, Unicode, observe

from jdaviz.core.custom_traitlets import FloatHandleEmpty
from jdaviz.core.events import (AddDataMessage, RemoveDataMessage, DataRenamedMessage,
                                ViewerAddedMessage, ViewerRemovedMessage)
from jdaviz.core.registries import tray_registry
from jdaviz.core.spectral_line_layers import (rename_spectral_line_component,
                                              sync_spectral_line_components)
from jdaviz.core.template_mixin import (PluginTemplateMixin, ViewerSelectMixin, LoadersMixin,
                                        EditableSelectPluginComponent)
from jdaviz.core.user_api import PluginUserApi

__all__ = ['SpectralLines']


@tray_registry('g-spectral-lines', label="Spectral Lines", category="data:analysis")
class SpectralLines(PluginTemplateMixin, ViewerSelectMixin, LoadersMixin):
    template_file = __file__, "spectral_lines.vue"
    loaders_restrict_to_formats = ['Spectral Lines']

    component_mode = Unicode().tag(sync=True)
    component_edit_value = Unicode().tag(sync=True)
    component_items = List().tag(sync=True)
    component_selected = Unicode().tag(sync=True)

    # redshift for all lines in the currently selected component. kept in sync
    # with the corresponding entry in self._components
    redshift = FloatHandleEmpty(0).tag(sync=True)
    redshift_slider = Float(0).tag(sync=True)
    redshift_slider_half_range = Float(0.1).tag(sync=True)
    redshift_slider_step = Float(0.001).tag(sync=True)
    redshift_slider_digits = Int(3).tag(sync=True)

    # read-only: per-line info (name, rest, obs, show) for the currently
    # selected component, for display in the UI
    component_lines = List().tag(sync=True)

    # read-only: label of the data-collection table holding the spectral lines.
    # each component corresponds to a 'observed wavelength:<component>' column in
    # this table.
    line_table = Unicode().tag(sync=True)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        # maps component label to other info that is set per component (e.g redshift,
        # eventually plotting options). this is kept in sync with the component
        # select widget and is responsive to deleting or renaming components
        self._components = {}

        self._syncing_component_info = False
        self._renaming_component = False
        self._updating_redshift_from_slider = False
        self._resetting_redshift_slider = False
        self._redshift_slider_base = 0.0
        self._redshift_slider_viewers = {}

        self.viewer.add_filter('is_spectrum_viewer')

        self.component = EditableSelectPluginComponent(
            self,
            name='component',
            mode='component_mode',
            edit_value='component_edit_value',
            items='component_items',
            selected='component_selected',
            manual_options=['default'],
            on_add=self._on_component_add,
            on_rename=self._on_component_rename,
            on_remove=self._on_component_remove,
        )

        self.hub.subscribe(self, AddDataMessage,
                           handler=self._on_viewer_data_changed)

        self.hub.subscribe(self, RemoveDataMessage,
                           handler=self._on_viewer_data_changed)

        self.hub.subscribe(self, ViewerAddedMessage, handler=self._on_viewer_added)
        self.hub.subscribe(self, ViewerRemovedMessage, handler=self._on_viewer_removed)

        # keep track of the spectral lines table in the data collection: pick up
        # a newly loaded line table, follow it if renamed, and drop the association
        # if it gets deleted.
        self.hub.subscribe(self, DataCollectionAddMessage,
                           handler=self._on_data_collection_add)

        self.hub.subscribe(self, DataCollectionDeleteMessage,
                           handler=self._on_data_collection_delete)

        self.hub.subscribe(self, DataRenamedMessage,
                           handler=self._on_data_renamed)

        self.hub.subscribe(self, NumericalDataChangedMessage,
                           handler=self._on_line_table_changed)
        self.hub.subscribe(self, ComponentsChangedMessage,
                           handler=self._on_line_table_changed)

        self.observe_traitlets_for_relevancy(
            traitlets_to_observe=['viewer_items'],
            irrelevant_msg_callback=self._irrelevant_msg_callback
        )

        self._plugin_description = 'Plot spectral lines.'
        self.docs_link = f'https://jdaviz.readthedocs.io/en/{self.vdocs}/plugins/spectral_lines.html'  # noqa

        for viewer in self._app._viewer_store.values():
            self._watch_spectrum_viewer(viewer)
        self._update_redshift_slider_range()

    def _irrelevant_msg_callback(self, *args):
        if not hasattr(self, 'viewer'):
            return None

        if not getattr(self._app.state, 'dev_spectral_lines', False):
            return 'Spectral Lines unavailable (requires dev_spectral_lines to be enabled)'

        has_spectrum_data = (len(self.viewer_items) > 0
                             and self.viewer.selected_obj is not None
                             and len(self.viewer.selected_obj.state.layers) > 0)

        if has_spectrum_data or self._table_viewer_has_line_table():
            return ''

        return ('Spectral Lines unavailable without either data loaded in a spectrum '
                'viewer or a line list loaded in a table viewer')

    def _table_viewer_has_line_table(self):
        """Whether any table viewer is currently displaying data loaded via the
        Spectral Line Database loader."""
        from jdaviz.configs.default.plugins.viewers import JdavizTableViewer
        for viewer in self._app._viewer_store.values():
            if not isinstance(viewer, JdavizTableViewer):
                continue
            for layer in viewer.state.layers:
                if getattr(layer.layer, 'meta', {}).get('_importer') == 'SpectralLinesImporter':
                    return True
        return False

    def _default_component_info(self):
        """Default entry stored per-component in ``self._components``."""
        # 'show' maps line-table row index to visibility (defaults to True)
        return {'redshift': 0.0, 'show': {}}

    def _watch_spectrum_viewer(self, viewer):
        if not hasattr(viewer, '_sync_spectral_line_links'):
            return
        viewer_id = getattr(viewer, 'reference_id', id(viewer))
        if viewer_id in self._redshift_slider_viewers:
            return
        self._redshift_slider_viewers[viewer_id] = viewer
        for attribute in ('x_min', 'x_max', 'layers'):
            viewer.state.add_callback(attribute, self._update_redshift_slider_range)

    def _on_viewer_added(self, msg):
        viewer = self._app.get_viewer_by_id(msg.viewer_id)
        if viewer is not None:
            self._watch_spectrum_viewer(viewer)
        self._update_redshift_slider_range()

    def _on_viewer_removed(self, msg):
        viewer = self._redshift_slider_viewers.pop(msg.viewer_id, None)
        if viewer is not None:
            for attribute in ('x_min', 'x_max', 'layers'):
                viewer.state.remove_callback(attribute, self._update_redshift_slider_range)
        self._update_redshift_slider_range()

    def _on_spectrum_slider_range_changed(self, *args):
        self._update_redshift_slider_range()

    def _update_redshift_slider_range(self, *args):
        """Use the widest visible selected-component spectrum view, or a fallback."""
        half_range = 0.1
        if self.component_selected:
            component_label = self._component_col_name(self.component_selected)
            candidates = []
            for viewer in self._app._viewer_store.values():
                if not hasattr(viewer, '_sync_spectral_line_links'):
                    continue
                x_min, x_max = viewer.state.x_min, viewer.state.x_max
                if x_min is None or x_max is None or not np.isfinite([x_min, x_max]).all():
                    continue
                component_visible = any(
                    layer.visible
                    and getattr(layer.layer, 'meta', {}).get('_importer') ==
                    'SpectralLinesComponent'
                    and getattr(layer.layer, 'meta', {}).get('_spectral_line_column') ==
                    component_label
                    for layer in viewer.layers
                )
                if not component_visible:
                    continue
                midpoint = abs((x_max + x_min) / 2)
                if midpoint == 0:
                    continue
                width = abs(x_max - x_min) / midpoint
                if np.isfinite(width) and width > 0:
                    candidates.append(width)
            if candidates:
                half_range = max(candidates)
                digits = -np.log10(half_range)
                digits = max(2, int(np.ceil(digits))) if digits > 0 else 1
                half_range = float(np.round(half_range, digits))
                self.redshift_slider_digits = max(3, digits + 1)
            else:
                self.redshift_slider_digits = 3

        half_range = max(half_range, abs(self.redshift_slider))
        self.redshift_slider_half_range = half_range
        self.redshift_slider_step = half_range * 2 / 1000

    @staticmethod
    def _component_col_name(lbl):
        """Name of the line-table column corresponding to a component."""
        return f'observed wavelength:{lbl}'

    def _get_selected_line_table(self):
        """The glue Data object for the selected spectral lines table, or None."""
        if self.line_table and self.line_table in self._app.data_collection.labels:
            return self._app.data_collection[self.line_table]
        return None

    def _get_all_line_tables(self):
        """All data collection entries from the Spectral Lines importer"""
        return [data for data in self._app.data_collection
                if data.meta.get('_importer') == 'SpectralLinesImporter']

    def _on_line_table_changed(self, msg):
        if self._renaming_component:
            return
        # Do not activate unplotted sources; the helper owns component synchronization.
        sync_spectral_line_components(self._app, msg.sender)
        self._update_redshift_slider_range()

    def _get_data_component_id(self, data, col_name):
        """ComponentID in ``data`` with label ``col_name``, or None."""
        for cid in data.components:
            if cid.label == col_name:
                return cid
        return None

    def _add_component_column(self, lbl, data=None):
        """
        Add or update the 'observed wavelength:<lbl>' column in the line table,
        applying the component's redshift to the table's original spectral
        location column (recomputed from the original values each time to
        avoid building up precision errors).
        """
        if data is None:
            data = self._get_selected_line_table()
        if data is None:
            return

        source_col = data.meta.get('_jdaviz_loader_spectral_loc_col')
        source_cid = (self._get_data_component_id(data, source_col)
                      if source_col is not None else None)
        if source_cid is None:
            return

        redshift = self._components.get(lbl, self._default_component_info())['redshift']
        col_name = self._component_col_name(lbl)
        values = data[source_cid] * (1 + redshift)
        units = data.get_component(source_cid).units
        cid = self._get_data_component_id(data, col_name)
        self._track_component_column(data, col_name)
        if cid is None:
            # column does not exist yet
            data.add_component(Component(values, units=units), col_name)
        else:
            # column exists, just update values
            data.get_component(cid).units = units
            data.update_components({cid: values})

    @staticmethod
    def _track_component_column(data, col_name, remove=False):
        """Keep the list of plugin-added columns in ``data.meta`` up to date so
        table viewers protect them from deletion and sync them on rename."""
        cols = data.meta.setdefault('_jdaviz_plugin_component_column', [])
        if remove:
            if col_name in cols:
                cols.remove(col_name)
        elif col_name not in cols:
            cols.append(col_name)

    def _get_line_names(self, data):
        """Values of the line-name column recorded by the loader, or None."""
        linename_col = data.meta.get('_jdaviz_loader_linename_col')
        cid = (self._get_data_component_id(data, linename_col)
               if linename_col is not None else None)
        if cid is None:
            return None
        comp = data.get_component(cid)
        # categorical (string) components store original values in .labels
        return comp.labels if hasattr(comp, 'labels') else data[cid]

    def _update_component_lines(self):
        """
        Rebuild ``component_lines`` (name, rest, observed wavelength, and
        visibility of each line) for the currently selected component.
        """
        data = self._get_selected_line_table()
        source_col = (data.meta.get('_jdaviz_loader_spectral_loc_col')
                      if data is not None else None)
        source_cid = (self._get_data_component_id(data, source_col)
                      if source_col is not None else None)
        if source_cid is None:
            self.component_lines = []
            return

        if self.component_selected:
            info = self._components.setdefault(self.component_selected,
                                               self._default_component_info())
        else:
            info = self._default_component_info()

        rest_values = data[source_cid]
        unit = data.get_component(source_cid).units or ''
        names = self._get_line_names(data)

        self.component_lines = [
            {'linename': str(names[i]) if names is not None else f'Line {i + 1}',
             'rest': float(rest),
             'obs': float(rest) * (1 + info['redshift']),
             'unit': unit,
             'show': bool(info['show'].get(i, True))}
            for i, rest in enumerate(rest_values)
        ]

    def vue_toggle_line_visibility(self, line_ind):
        if not self.component_selected:
            return
        info = self._components.setdefault(self.component_selected,
                                           self._default_component_info())
        info['show'][line_ind] = not info['show'].get(line_ind, True)
        self._update_component_lines()

    def _remove_component_column(self, lbl):
        for data in self._get_all_line_tables():
            cid = self._get_data_component_id(data, self._component_col_name(lbl))
            if cid is not None:
                # Install the replacement primary link before Glue redraws
                # artists whose source column is being removed.
                with self._app.data_collection.delay_link_manager_update():
                    self._track_component_column(data, cid.label, remove=True)
                    sync_spectral_line_components(self._app, data)
                    for viewer in list(self._app._viewer_store.values()):
                        if hasattr(viewer, '_sync_spectral_line_links'):
                            viewer._sync_spectral_line_links()
                data.remove_component(cid)

    def _on_component_add(self, lbl):
        self._components.setdefault(lbl, self._default_component_info())
        for data in self._get_all_line_tables():
            self._add_component_column(lbl, data=data)

    def _on_component_rename(self, old_lbl, new_lbl):
        info = self._components.pop(old_lbl, self._default_component_info())
        self._components[new_lbl] = info

        tables = self._get_all_line_tables()
        old_col = self._component_col_name(old_lbl)
        new_col = self._component_col_name(new_lbl)
        self._renaming_component = True
        try:
            # Rename component data first, so sync never deletes/recreates them while
            # the source columns transition to their new names.
            rename_spectral_line_component(self._app, old_lbl, new_lbl)
            for data in tables:
                cid = self._get_data_component_id(data, old_col)
                if cid is None:
                    continue
                self._track_component_column(data, old_col, remove=True)
                self._track_component_column(data, new_col)
                # Preserve links and artists holding this exact local ID.
                cid.label = new_col
            # The label setter emits DataRenameComponentMessage, not
            # ComponentsChangedMessage. Notify other component consumers once
            # every source column and its metadata have been renamed.
            for data in tables:
                self.hub.broadcast(ComponentsChangedMessage(data))
        finally:
            self._renaming_component = False
        for data in tables:
            sync_spectral_line_components(self._app, data)

    def _on_component_remove(self, lbl):
        self._components.pop(lbl, None)
        self._remove_component_column(lbl)

    @observe('component_selected')
    def _on_component_selected_changed(self, change=None):
        # load the redshift for the newly-selected component into the traitlet,
        # creating a default entry the first time this component is seen
        if self.component_selected:
            info = self._components.setdefault(self.component_selected,
                                               self._default_component_info())
        else:
            # no component selected (encountered when removing the final component)
            info = self._default_component_info()

        self._syncing_component_info = True
        try:
            self.redshift = info['redshift']
        finally:
            self._syncing_component_info = False

        self._set_redshift_slider_base(info['redshift'])
        self._update_component_lines()
        self._update_redshift_slider_range()

    def _set_redshift_slider_base(self, redshift):
        self._redshift_slider_base = float(redshift)
        self._resetting_redshift_slider = True
        try:
            self.redshift_slider = 0
        finally:
            self._resetting_redshift_slider = False

    @observe('redshift_slider')
    def _on_redshift_slider_changed(self, change):
        if (self._resetting_redshift_slider or self._syncing_component_info
                or not self.component_selected):
            return
        self._updating_redshift_from_slider = True
        try:
            self.redshift = self._redshift_slider_base + change['new']
        finally:
            self._updating_redshift_from_slider = False

    def vue_slider_reset(self, event=None):
        """Rebase the relative slider at the current redshift after release."""
        if self.redshift == '':
            return
        self._set_redshift_slider_base(self.redshift)

    @observe('redshift')
    def _on_redshift_changed(self, change):
        if self._syncing_component_info or not self.component_selected:
            # either this is us loading a value above (not a user edit), or there is
            # currently no selected component to store the value against
            return
        if self.redshift == '':
            return
        if not self._updating_redshift_from_slider:
            self._set_redshift_slider_base(self.redshift)
        self._components.setdefault(self.component_selected, self._default_component_info())
        self._components[self.component_selected]['redshift'] = self.redshift
        for data in self._get_all_line_tables():
            self._add_component_column(self.component_selected, data=data)
        self._update_component_lines()

    @property
    def user_api(self):
        return PluginUserApi(self, expose=('component', 'add_component',
                                           'remove_component', 'rename_component',
                                           'redshift'))

    def _on_viewer_data_changed(self, msg=None):
        if msg is not None and getattr(msg, 'viewer', None) is not None:
            self._watch_spectrum_viewer(msg.viewer)
        self._update_redshift_slider_range()
        self._set_relevant()
        if self.disabled_msg or self.irrelevant_msg:
            return

    def _on_data_collection_add(self, msg):
        # only interested in line-list tables
        data = msg.data
        if data.meta.get('_importer') != 'SpectralLinesImporter':
            return

        self.line_table = data.label

        # add a rest-wavelength column for every existing component
        for lbl in self.component.choices:
            self._components.setdefault(lbl, self._default_component_info())
            self._add_component_column(lbl, data=data)

        sync_spectral_line_components(self._app, data)
        self._update_component_lines()
        self._update_redshift_slider_range()

    def _on_data_collection_delete(self, msg):
        if msg.data.label == self.line_table:
            self.line_table = ''
            self._update_component_lines()
        self._update_redshift_slider_range()

    def _on_data_renamed(self, msg):
        if msg.old_label == self.line_table:
            self.line_table = msg.new_label

    def _update_loader_items(self):
        super()._update_loader_items()

        default_name = 'spectral line database'
        if any(item['name'] == default_name for item in self.loader_items):
            self.loader_selected = default_name

    def rename_component(self, old_lbl, new_lbl):
        """
        Rename an existing component instance

        Parameters
        ----------
        old_lbl : string
            current label of the component
        new_lbl : string
            new label of the component
        """
        # NOTE: the component will call _on_component_rename after updating
        self.component.rename_choice(old_lbl, new_lbl)

    def add_component(self, lbl):
        """
        Add a new component instance, and set it as selected.  Once selected, the traitlets
        will then control the options of the new component.

        Parameters
        ----------
        lbl : string
            label of the component
        """
        # TODO: ability to pass options which would avoid updating the marks until all are set,
        # probably by setattr(self.user_api, k, v) (and checks in advance that all are valid?)
        self.component.add_choice(lbl, set_as_selected=True)

    def remove_component(self, lbl):
        """
        Remove a component instance.  If selected, the selected component will default to the
        first entry in the list.

        Parameters
        ----------
        lbl : string
            label of the component
        """
        # NOTE: the component will call _on_component_remove after updating
        self.component.remove_choice(lbl)
