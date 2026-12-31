import os

from contextlib import contextmanager
from traitlets import Bool, Dict, Unicode, Integer, List, observe

from glue.core.edit_subset_mode import (AndMode, AndNotMode, OrMode,
                                        ReplaceMode, XorMode, NewMode)
from glue.core.message import SubsetDeleteMessage
from glue.core.roi import (RectangularROI, CircularROI,
                           EllipticalROI, CircularAnnulusROI, XRangeROI)
from glue.core.subset import CompositeSubsetState, RangeSubsetState, RoiSubsetState

from glue.icons import icon_path
from glue_jupyter.common.toolbar_vuetify import read_icon
from glue.viewers.scatter.state import ScatterLayerState
from glue_jupyter.bqplot.image import BqplotImageView

from jdaviz.core.events import (AddDataMessage, ChangeRefDataMessage,
                                IconsUpdatedMessage, LayersFinalizedMessage,
                                LinkUpdatedMessage, ViewerRenamedMessage)
from jdaviz.core.template_mixin import (SnackbarMessage, TemplateMixin, LayerSelect,
                                        LayerSelectMixin, DatasetSelectMixin)
from jdaviz.core.sonified_layers import SonifiedLayerState, SonifiedDataLayerArtist
from jdaviz.core.user_api import UserApiWrapper
from jdaviz.utils import cmap_samples, is_not_wcs_only


__all__ = ['DataMenu']


SUBSET_TOOL_IDS = {'circle': 'bqplot:truecircle',
                   'rectangle': 'bqplot:rectangle',
                   'ellipse': 'bqplot:ellipse',
                   'annulus': 'bqplot:circannulus',
                   'xrange': 'bqplot:xrange',
                   'yrange': 'bqplot:yrange'}

SUBSET_NAMES = {v: k for k, v in SUBSET_TOOL_IDS.items()}

SUBSET_MODES = {
    'new': NewMode,
    'replace': ReplaceMode,
    'or': OrMode,
    'and': AndMode,
    'xor': XorMode,
    'andnot': AndNotMode,
}


class DataMenu(TemplateMixin, LayerSelectMixin, DatasetSelectMixin):
    """Viewer Data Menu

    Only the following attributes and methods are available through the
    :ref:`public API <plugin-apis>`:

    * :meth:`open_menu`
    * :meth:`data_labels_loaded`
    * :meth:`data_labels_visible`
    * :meth:`data_labels_unloaded`
    * ``layer`` (:class:`~jdaviz.core.template_mixin.LayerSelect`):
        actively selected layer(s)
    * ``orientation`` (:class:`~jdaviz.core.template_mixin.LayerSelect`):
        orientation chosen for the viewer, if applicable
    * :meth:`set_layer_visibility`
    * :meth:`toggle_layer_visibility`
    * :meth:`create_subset`
    * :meth:`modify_subset`
    * :meth:`resize_subset_in_viewer`
    * :meth:`add_data`
    * :meth:`view_info`
    * :meth:`remove_from_viewer`
    * :meth:`remove_from_app`
    """
    template_file = __file__, "data_menu.vue"

    force_open_menu = Bool(False).tag(sync=True)

    viewer_id = Unicode().tag(sync=True)
    viewer_reference = Unicode().tag(sync=True)

    icons = Dict().tag(sync=True)
    layer_icons = Dict().tag(sync=True)  # read-only, see app.state.layer_icons
    viewer_icons = Dict().tag(sync=True)  # read-only, see app.state.viewer_icons

    visible_layers = Dict().tag(sync=True)  # read-only, set by viewer

    orientation_enabled = Bool(False).tag(sync=True)
    orientation_align_by_wcs = Bool(False).tag(sync=True)
    orientation_layer_items = List().tag(sync=True)
    orientation_layer_selected = Unicode().tag(sync=True)

    viewer_supports_visible_toggle = Bool(True).tag(sync=True)
    disabled_layers_due_to_pixel_sky_mismatch = List().tag(sync=True)

    cmap_samples = Dict(cmap_samples).tag(sync=True)
    subset_tools = List().tag(sync=True)

    dm_layer_selected = List().tag(sync=True)

    loaded_n_data = Integer(0).tag(sync=True)
    selected_n_layers = Integer(0).tag(sync=True)
    selected_n_data = Integer(0).tag(sync=True)
    selected_n_subsets = Integer(0).tag(sync=True)

    info_enabled = Bool(False).tag(sync=True)
    info_tooltip = Unicode().tag(sync=True)

    delete_enabled = Bool(False).tag(sync=True)
    delete_tooltip = Unicode().tag(sync=True)
    delete_viewer_tooltip = Unicode().tag(sync=True)
    delete_app_enabled = Bool(False).tag(sync=True)
    delete_app_tooltip = Unicode().tag(sync=True)

    subset_edit_enabled = Bool(False).tag(sync=True)
    subset_edit_tooltip = Unicode().tag(sync=True)
    subset_resize_in_viewer_enabled = Bool(True).tag(sync=True)

    subset_edit_modes = List().tag(sync=True)

    rename_error_messages = Dict({}).tag(sync=True)
    # Track pending rename targets: {old_label: {'new_label': str, 'is_subset': bool}}
    _pending_renames = {}
    focus_mode = Bool(False).tag(sync=True)

    def __init__(self, viewer, *args, **kwargs):
        super().__init__(*args, **kwargs)

        # Trigger the loading of ipyvuedraggable in the frontend in notebook and Solara.
        # ipyvuedraggable.Draggable()
        self._viewer = viewer
        self._during_select_sync = False

        from jdaviz.configs.default.plugins.viewers import JdavizTableViewer
        self.viewer_supports_visible_toggle = not isinstance(self._viewer, JdavizTableViewer)

        # TODO: refactor how this is applied by default to go through filters directly
        self.layer.remove_filter('filter_is_root')
        self.layer.add_filter(is_not_wcs_only)
        self.layer.multiselect = True
        self.layer.sort_by = 'zorder'
        self.layer._default_mode = 'empty'

        # we'll use a modified version of the dataset mixin to have a filtered
        # list of data entries in the app that are not in the current viewer.
        # changing the selection has no consequence.
        def data_not_in_viewer(data):
            return data.label not in self.layer.choices

        self.dataset.filters = ['is_not_wcs_only', 'not_child_layer',
                                data_not_in_viewer]

        self.orientation = LayerSelect(self,
                                       'orientation_layer_items',
                                       'orientation_layer_selected',
                                       'viewer_id',
                                       only_wcs_layers=True)

        self.orientation_enabled = (self.config in ('imviz', 'deconfigged')
                                    and viewer.__class__.__name__ == 'ImvizImageView')

        # first attach callback to catch any updates to viewer/layer icons and then
        # set their initial state
        self.hub.subscribe(self, IconsUpdatedMessage, self._on_app_icons_updated)
        self.hub.subscribe(self, AddDataMessage, handler=lambda _: self._set_viewer_id())
        self.hub.subscribe(self, LayersFinalizedMessage, handler=self._on_layers_finalized)
        self.hub.subscribe(self, LinkUpdatedMessage, handler=self._on_link_changed)
        self.hub.subscribe(self, SubsetDeleteMessage, handler=lambda msg: self._remove_subset_from_layers(msg.subset))  # noqa
        self.hub.subscribe(self, ChangeRefDataMessage, handler=self._on_refdata_change)
        self.hub.subscribe(self, ViewerRenamedMessage, handler=self._on_viewer_renamed_message)
        self.viewer_icons = dict(self._app.state.viewer_icons)
        self.layer_icons = dict(self._app.state.layer_icons)

        self.subset_edit_modes = [{'glue_name': 'replace', 'icon': read_icon(os.path.join(icon_path("glue_replace", icon_format="svg")), 'svg+xml')},  # noqa
                                  {'glue_name': 'or', 'icon': read_icon(os.path.join(icon_path("glue_or", icon_format="svg")), 'svg+xml')},  # noqa
                                  {'glue_name': 'and', 'icon': read_icon(os.path.join(icon_path("glue_and", icon_format="svg")), 'svg+xml')},  # noqa
                                  {'glue_name': 'xor', 'icon': read_icon(os.path.join(icon_path("glue_xor", icon_format="svg")), 'svg+xml')},  # noqa
                                  {'glue_name': 'andnot', 'icon': read_icon(os.path.join(icon_path("glue_andnot", icon_format="svg")), 'svg+xml')}]  # noqa

        # this currently assumes that toolbar.tools_data is set at init and does not change
        # if we ever support dynamic tool registration, this will need to be updated
        self.subset_tools = [{'id': k, 'img': v['img'], 'name': SUBSET_NAMES.get(k, k)}
                             for k, v in self._viewer.toolbar.tools_data.items()
                             if k in SUBSET_TOOL_IDS.values()]

        self.icons = {k: v for k, v in self._app.state.icons.items()}
        self.prevent_layer_items_recursion = False

        # track focus mode
        self._app.state.add_callback('focus_viewer', self._on_focus_viewer_changed)
        self._on_focus_viewer_changed()

    def _on_focus_viewer_changed(self, *args):
        self.focus_mode = (self.app.state.focus_viewer == getattr(self._viewer, 'reference', None))

    @property
    def user_api(self):
        expose = ['open_menu', 'layer', 'set_layer_visibility', 'toggle_layer_visibility',
                  'create_subset', 'modify_subset', 'resize_subset_in_viewer', 'add_data',
                  'rename', 'view_info', 'remove_from_viewer', 'remove_from_app']
        if not self.viewer_supports_visible_toggle:
            expose = [e for e in expose
                      if e not in ('set_layer_visibility', 'toggle_layer_visibility',
                                   'create_subset', 'modify_subset')]
        readonly = ['data_labels_loaded', 'data_labels_visible', 'data_labels_unloaded']
        if self._app.config in ('imviz', 'deconfigged'):
            expose += ['orientation']
        return UserApiWrapper(self, expose=expose, readonly=readonly)

    def open_menu(self):
        """
        Open all instances of the data menu.
        """
        self.force_open_menu = True

    @property
    def existing_subset_labels(self):
        return [sg.label for sg in self._app.data_collection.subset_groups]

    @property
    def existing_sonified_labels(self):
        return [sd.layer.label for sd in self._viewer.state.layers
                if isinstance(sd, SonifiedLayerState)]

    @property
    def data_labels_loaded(self):
        return [layer['label'] for layer in self.layer_items
                if layer['label'] not in self.existing_subset_labels]

    @property
    def data_labels_visible(self):
        return [layer['label'] for layer in self.layer_items
                if layer['label'] not in self.existing_subset_labels and layer['visible']]

    @property
    def data_labels_unloaded(self):
        return self.dataset.choices

    def _remove_subset_from_layers(self, msg={}):
        if not hasattr(self, 'layer'):
            return

        # on SubsetDeleteMessage, message is sent before self.layer is updated, so update
        # layer visible to ensure icon is updated in data menu
        if msg.label not in self.existing_subset_labels:
            for layer in self._viewer.layers:
                if layer.layer.label == msg.label:
                    self.layer._update_items(remove_subset=msg.label)

    def _set_viewer_id(self):
        # viewer_ids are not populated on the viewer at init, so we'll keep checking and set
        # these the first time that they are available
        if len(self.viewer_id) and len(self.viewer_reference):
            return
        try:
            self.viewer_id = getattr(self._viewer, '_reference_id', '')
            self.viewer_reference = self._viewer.reference
            self.layer.viewer = self._viewer.reference
        except AttributeError:
            return
        self._on_refdata_change()

    def _on_app_icons_updated(self, msg):
        if msg.icon_type == 'viewer':
            self.viewer_icons = msg.icons
        elif msg.icon_type == 'layer':
            self.layer_icons = msg.icons
        self._set_viewer_id()

    def _on_layers_finalized(self, msg=None):
        # when a source catalog is added, set visibility based on alignment type
        # and presence of pixel and/or world coordinates.
        new_data = msg.data
        if new_data.meta.get('_importer') == 'SourceCatalogImporter':
            self._handle_catalog_layer_visibility(layers=[new_data])

    def _on_link_changed(self, msg=None):

        if len(self._viewer.layers):
            layers = [layer.layer for layer in self._viewer.layers]
            self._handle_catalog_layer_visibility(layers=layers)

    def _handle_catalog_layer_visibility(self, layers=None):
        """
        When a catalog layer is added, check if it should be visible based on
        presence of pixel/world coordinates and viewer alignment.

        If a catalog contains sky coordinates only and the viewer is aligned by
        pixels, hide the layer and show a snackbar message (and vice versa for
        world coordinates only and viewer aligned by WCS). If visibility is
        toggled off for this reason, the visibility toggle is greyed out in the
        data menu so it can not be toggled on again until the viewer alignment
        is changed.
        """

        if layers is None:
            return
        if not isinstance(self._viewer, BqplotImageView):
            # then not an image viewer that supports WCS linking anyways
            return

        hiding_due_to_pixel_sky_mismatch = []
        coord_type = None
        align_type = None

        for layer in layers:
            if hasattr(layer, 'meta'):
                if layer.meta.get('_importer') == 'SourceCatalogImporter':
                    ra_col = layer.meta.get('_jdaviz_loader_ra_col')
                    dec_col = layer.meta.get('_jdaviz_loader_dec_col')
                    x_col = layer.meta.get('_jdaviz_loader_x_col')
                    y_col = layer.meta.get('_jdaviz_loader_y_col')

                    comp_labels = [str(x) for x in layer.component_ids()]

                    has_world = ra_col in comp_labels and dec_col in comp_labels
                    has_pixel = x_col in comp_labels and y_col in comp_labels
                    align_by_wcs = self.orientation_align_by_wcs

                    if not ((align_by_wcs and has_world) or (not align_by_wcs and has_pixel)):  # noqa
                        coord_type = "pixel" if has_pixel else "world"
                        align_type = "WCS" if align_by_wcs else "Pixel"
                        self.set_layer_visibility(layer.label, False)
                        hiding_due_to_pixel_sky_mismatch.append(layer.label)

            if len(hiding_due_to_pixel_sky_mismatch):
                plural = 's' if len(hiding_due_to_pixel_sky_mismatch) > 1 else ''
                m = (f"Hiding Source Catalog layer{plural} {hiding_due_to_pixel_sky_mismatch} in "
                     f"'{self.viewer_reference}. Catalog{plural} contains {coord_type} "
                     f"coordinates only, which do not match current viewer alignment "
                     f"({align_type}).")
                self.hub.broadcast(SnackbarMessage(m, color='warning', sender=self))

        self.disabled_layers_due_to_pixel_sky_mismatch = hiding_due_to_pixel_sky_mismatch

    def _on_refdata_change(self, msg=None):
        if msg is not None and msg.viewer_id != self.viewer_id:
            return
        if getattr(self._viewer.state, 'reference_data', None) is None:
            return
        self.orientation_align_by_wcs = self._viewer.state.reference_data.meta.get('_WCS_ONLY', False)  # noqa
        if self.orientation_align_by_wcs:
            with self.during_select_sync():
                ref_label = self._viewer.state.reference_data.label
                if ref_label not in self.orientation.choices:
                    self.orientation._update_items()
                self.orientation.selected = str(ref_label)
        else:
            # update catalog layer visibility based on alignment / presence
            # of pixel/world coordinates
            if len(self._viewer.layers):
                layers = [layer.layer for layer in self._viewer.layers if layer.visible is True]
                self._handle_catalog_layer_visibility(layers)

    def _on_viewer_renamed_message(self, msg):
        if self.viewer_reference == msg.old_viewer_ref:
            self.viewer_reference = msg.new_viewer_ref
            self._set_viewer_id()

    @observe('orientation_layer_selected')
    def _orientation_layer_selected_changed(self, event={}):
        if not hasattr(self, 'orientation'):
            return
        if self._during_select_sync:
            return
        op = self._viewer.jdaviz_helper.plugins['Orientation']
        op._obj.set_orientation_for_viewer(event.get('new'), self.viewer_id)

    @contextmanager
    def during_select_sync(self):
        self._during_select_sync = True
        try:
            yield
        except Exception:  # pragma: no cover
            self._during_select_sync = False
            raise
        self._during_select_sync = False

    @observe('dm_layer_selected', 'layer_multiselect')
    def _dm_layer_selected_changed(self, event={}):
        if not hasattr(self, 'layer'):  # pragma: no cover
            return
        if self._during_select_sync:
            return
        if event.get('name') == 'layer_multiselect' and event.get('new'):
            return
        if not self.layer.multiselect and len(self.dm_layer_selected) > 1:
            # vue will still treat the element as a list, so we will include the
            # logic here to enforce single-select toggling
            self.dm_layer_selected = [self.dm_layer_selected[-1]]
            return
        if (event.get('name') == 'dm_layer_selected'
                and len(event.get('new')) == len(event.get('old'))):
            # not possible from UI interaction, but instead caused by a selected
            # layer being removed (deleting a selected subset, etc).  We want
            # to update dm_layer_selected in order to preserve layer.selected
            self._layers_changed(event)
            return
        with self.during_select_sync():
            # map index in dm_layer_selected (inverse order of layer_items)
            # to set self.layer.selected
            if len(self.layer_items):
                selected = [self.layer_items[i]['label']
                            for i in self.dm_layer_selected]
                if self.layer.multiselect:
                    self.layer.selected = selected
                else:
                    self.layer.selected = selected[0] if len(selected) else ''
            else:
                self.layer.selected = ''

    @observe('layer_selected', 'layer_items')
    def _layers_changed(self, event={}):
        # Avoid triggering this logic during app startup
        if not hasattr(self, '_viewer'):
            return

        # Have to count subsets + data, but not the invisible WCS layers in Imviz
        n_layers = len(set([lyr.layer.label for lyr in self._viewer.layers
                            if not (hasattr(lyr.layer, 'meta') and '_WCS_ONLY' in
                                    lyr.layer.meta and lyr.layer.meta['_WCS_ONLY'])]))

        if (event.get('name') == 'layer_items' and len(event['new']) == n_layers
                and isinstance(event.get('owner'), DataMenu)):
            # Setting layer.zorder causes a change to layer_items, which causes this function to be
            # immediately called again. Use this flag to prevent that.
            if self.prevent_layer_items_recursion:
                return

            self.prevent_layer_items_recursion = True

            label_order = [li['label'] for li in event["new"]
                           if li['is_subset'] is not None]
            not_in_order = [layer.layer.label for layer in self._viewer.layers
                            if layer.layer.label not in label_order]

            children_blocks = []
            data_and_children = []

            def _return_zorder_of_layers(layers):
                return [x.zorder for x in self._viewer.state.layers
                        if x.layer.label in layers]
            for data in self._app.data_collection:
                if self._app._get_assoc_data_children(data.label):
                    # If data has children, find their zorder blocks
                    # and return that as a list within a list of all
                    # data+children blocks
                    data_and_children.append(data.label)
                    data_and_children += (
                        self._app._get_assoc_data_children(data.label))
                    children_blocks.append(
                        _return_zorder_of_layers(
                            [data.label] +
                            self._app._get_assoc_data_children(data.label)))

            # Find old zorder of all layers previous to change
            old_layers = {item['label']: item['zorder'] for item in event['old']}

            # Build a map of child to parent for zorder adjustments
            child_to_parent = {child: data.label for data in self._app.data_collection
                               for child in self._app._get_assoc_data_children(data.label)}

            for layer in self._viewer.layers:
                # Skip reordering scatter layers in image viewers.
                if isinstance(self._viewer, BqplotImageView) and isinstance(layer.state, ScatterLayerState):  # noqa
                    continue
                if layer.layer.label in label_order:
                    new_zorder = len(label_order) - label_order.index(layer.layer.label)
                    if layer.layer.label not in data_and_children:
                        for x in children_blocks:

                            # skip empty blocks (still need to figure out why
                            # this is happening - without this, when you have a DQ
                            # layer in cubeviz, adding data to the spectrum 1D viewer
                            # results in an error because it is encountering an empty
                            # block here, but skipping seems to do the trick)
                            if not x:
                                continue

                            # If the projected new_zorder falls within a block of
                            # data+children, adjust to be just above or below the block
                            # depending on if the layer came from below or above, respectively
                            if min(x) <= new_zorder <= max(x):
                                # The old zorder was above the block and is moving down
                                if new_zorder < old_layers[layer.layer.label]:
                                    new_zorder = min(x)
                                # The old zorder was below the block and is moving up
                                else:
                                    new_zorder = max(x)
                    # If this is a child layer, ensure it stays above its parent
                    elif layer.layer.label in child_to_parent:
                        parent_label = child_to_parent[layer.layer.label]
                        # Find the parent's zorder
                        parent_zorder = None
                        for parent_layer in self._viewer.layers:
                            if parent_layer.layer.label == parent_label:
                                parent_zorder = parent_layer.zorder
                                break
                        # Child must have higher zorder than parent (rendered on top)
                        if parent_zorder is not None and new_zorder <= parent_zorder:
                            new_zorder = parent_zorder + 0.1
                else:
                    new_zorder = len(not_in_order) + len(label_order) - not_in_order.index(layer.layer.label)  # noqa

                if new_zorder != layer.zorder:
                    layer.zorder = new_zorder
                    self.layer._update_items()

            self.prevent_layer_items_recursion = False

            # Only trigger if the order expected in the message and the actual order differ
            if label_order != [li['label'] for li in self.layer_items if li['is_subset'] is not None]:  # noqa
                self.layer._update_items()

        if not hasattr(self, 'layer') or not self.layer.multiselect:  # pragma: no cover
            return
        if not self._during_select_sync:
            with self.during_select_sync():
                # map list of strings in self.layer.selected to indices in dm_layer_selected
                layer_labels = [layer['label'] for layer in self.layer_items]
                layer_selected = self.layer_selected if self.layer.multiselect else [self.layer_selected]  # noqa
                self.dm_layer_selected = [layer_labels.index(label) for label in layer_selected
                                          if label in layer_labels]

        subset_labels = self.existing_subset_labels

        if event.get('name') == 'layer_items':
            # changing the layers in the viewer needs to trigger an update to dataset_items
            # through the set filters
            self.dataset._update_items()
            self.loaded_n_data = len([lyr for lyr in self.layer.choices
                                      if lyr not in subset_labels])
            return

        # update internal counts and tooltips
        self.selected_n_layers = len(self.layer.selected)
        self.selected_n_subsets = len([lyr for lyr in self.layer.selected if lyr in subset_labels])
        self.selected_n_data = self.selected_n_layers - self.selected_n_subsets

        # user-friendly representation of selection
        selected_repr = ""
        if self.selected_n_data:
            selected_repr += f"data ({self.selected_n_data})"
        if self.selected_n_subsets:
            if self.selected_n_data:
                selected_repr += " and"
            if self.selected_n_subsets == 1:
                selected_repr += f" subset ({self.selected_n_subsets})"
            else:
                selected_repr += f" subsets ({self.selected_n_subsets})"

        # layer info rules
        if self.selected_n_layers == 1:
            if self.dm_layer_selected == [] or max(self.dm_layer_selected) >= len(self.layer_items):  # noqa pragma: no cover
                # Can happen during state transition but should immediately be followed up
                # with an update. Also get here when unloading all data.
                self.info_enabled = False
                self.info_tooltip = ''
            elif self.layer_items[self.dm_layer_selected[0]].get('from_plugin', False):
                self.info_enabled = False
                self.info_tooltip = 'Selected data layer is a plugin product and does not have metadata'  # noqa
            else:
                self.info_enabled = True
                if self.selected_n_data == 1:
                    self.info_tooltip = 'View metadata for selected data'
                else:
                    self.info_tooltip = 'View subset info for selected subset'
        else:
            self.info_enabled = False
            if self.selected_n_layers == 0:
                self.info_tooltip = 'Select a layer to view info'
            else:
                self.info_tooltip = 'Select a single layer to view info'

        # delete layer rules
        if self.selected_n_layers == 0:
            self.delete_tooltip = "Select layer(s) to delete"
            self.delete_enabled = False
        else:
            self.delete_tooltip = f"Remove selected {selected_repr}"
            self.delete_enabled = True

        # delete from entire app rules
        subset_str = "subset" if self.selected_n_subsets == 1 else "subsets"
        if self.selected_n_subsets and self.selected_n_data:
            self.delete_viewer_tooltip = f"Remove selected data and hide selected {subset_str} in this viewer"  # noqa
        elif self.selected_n_data:
            self.delete_viewer_tooltip = "Remove selected data from this viewer"
        elif self.selected_n_subsets:
            self.delete_viewer_tooltip = f"Hide selected {subset_str} in this viewer"

        delete_app_tooltip = "Remove from all viewers and application (permanent, might affect existing subsets)"  # noqa
        if self._app.config == 'cubeviz':
            # forbid deleting non-plugin generated data
            selected_items = self.layer.selected_item
            for i, layer in enumerate(self.layer.selected):
                if layer == '':
                    # In this case we removed everything from the viewer
                    continue
                if isinstance(self.layer.selected_obj[0][0], SonifiedDataLayerArtist):
                    self.delete_app_enabled = False
                    self.delete_app_tooltip = "Cannot delete sonified data from app"
                    break
                elif (layer not in self.existing_subset_labels
                      and selected_items['from_plugin'][i] is None):
                    self.delete_app_enabled = False
                    self.delete_app_tooltip = f"Cannot delete imported data from {self._app.config}"
                    break
            else:
                self.delete_app_enabled = True
                self.delete_app_tooltip = delete_app_tooltip
        else:
            self.delete_app_enabled = True
            self.delete_app_tooltip = delete_app_tooltip

        # subset edit rules
        if self.selected_n_subsets == 1 and self.selected_n_layers == 1:
            self.subset_edit_enabled = True
            self.subset_edit_tooltip = f"Edit {self.layer_selected[0]}"
        else:
            self.subset_edit_enabled = False
            if self.selected_n_subsets == 0:
                self.subset_edit_tooltip = "Select a subset to edit"
            else:
                self.subset_edit_tooltip = "Select a single subset to edit"
        self.layer._update_items()

    def set_layer_visibility(self, layer_label, visible=True):
        """
        Set the visibility of a layer in the viewer.

        Parameters
        ----------
        layer_label : str
            The label of the layer to set the visibility of.
        visible : bool
            Whether the layer should be visible or not.

        Returns
        -------
        dict
            A dictionary of the current visible layers.
        """
        if visible and layer_label in self.disabled_layers_due_to_pixel_sky_mismatch:
            raise ValueError(f"Layer '{layer_label}' cannot be made visible when "
                             "viewer is aligned by pixel coordinates.")
        for layer in self._viewer.layers:
            if layer.layer.label == layer_label:
                if isinstance(layer, SonifiedDataLayerArtist):
                    layer.audible = visible
                else:
                    layer.visible = visible
            elif hasattr(layer.layer, 'data') and layer.layer.data.label == layer_label:
                layer.visible = layer.layer.label in self.visible_layers
            if not visible and self._app._get_assoc_data_parent(layer.layer.label) == layer_label:
                # then this is a child-layer of a parent-layer that is being hidden
                # so also hide the child-layer
                layer.visible = False

            if layer.state.visible != layer.visible:
                layer.state.visible = layer.visible

        # Update items once after all visibility changes are made
        self.layer._update_items()

        if visible and (parent_label := self._app._get_assoc_data_parent(layer_label)):
            # ensure the parent layer is also visible
            self.set_layer_visibility(parent_label, visible=True)

        return self.visible_layers

    def toggle_layer_visibility(self, layer_label):
        """
        Toggle the visibility of a layer in the viewer.

        Parameters
        ----------
        layer_label : str
            The label of the layer to toggle the visibility of.

        Returns
        -------
        bool
            The new visibility state of the layer.
        """
        visible = layer_label not in self.visible_layers
        self.set_layer_visibility(layer_label, visible=visible)
        return visible

    def vue_set_layer_visibility(self, info, *args):
        return self.set_layer_visibility(info.get('layer'), info.get('value'))  # pragma: no cover

    def add_data(self, *data_labels):
        """
        Add a dataset to the viewer.

        Parameters
        ----------
        *data_labels : str
            The label(s) of the dataset to add to the viewer.
        """
        available = self.dataset.choices

        unavailable = [data_label for data_label in data_labels
                       if data_label not in available]
        if len(unavailable):
            raise ValueError(f"Data labels {unavailable} not able to be loaded into '{self.viewer_id}'. Must be one of: {available}")  # noqa

        for data_label in data_labels:
            self._app.add_data_to_viewer(self.viewer_id, data_label)

    def vue_add_data_to_viewer(self, info, *args):
        self.add_data(info.get('data_label'))  # pragma: no cover

    def rename(self, old_label, new_label):
        """
        Rename a data item in the application.

        Parameters
        ----------
        old_label : str
            The current label of the data item.
        new_label : str
            The new label to assign to the data item.
        -----------
        """
        if self._is_spectral_line_component(old_label):
            raise ValueError("Spectral-line component layers cannot be renamed")

        # Check if this is a subset by looking in subset_groups
        is_subset = any(sg.label == old_label for sg in self._app.data_collection.subset_groups)

        if is_subset:
            self._app._rename_subset(old_label, new_label)
        else:
            self._app.rename_data(old_label, new_label)

    def _is_spectral_line_component(self, label):
        if label not in self._app.data_collection.labels:
            return False
        return (self._app.data_collection[label].meta.get('_importer') ==
                'SpectralLinesComponent')

    def _reset_rename_error_messages(self, old_label):
        """
        Clear rename error messages for the given label.

        Also clears error messages in other labels that reference this label
        (e.g., if editing label A and error says "same as label B", when B is renamed,
        this clears the error for A since the conflict no longer exists).

        Parameters
        ----------
        old_label : str
            The label for which to clear error messages.
        """
        # Build new dictionary excluding old_label and any messages that mention it
        self.rename_error_messages = {label: msg
                                      for label, msg in self.rename_error_messages.items()
                                      if label != old_label and old_label not in msg}
        # Also remove from pending renames
        self._pending_renames.pop(old_label, None)

    def _revalidate_pending_renames(self):
        """
        Re-validate all pending renames after a rename completes.
        """
        for old_label, info in list(self._pending_renames.items()):
            try:
                self._app.check_rename_availability(
                    old_label, info['new_label'], is_subset=info.get('is_subset', False)
                )
            except ValueError as e:
                self.rename_error_messages = {**self.rename_error_messages, old_label: str(e)}
            else:
                if old_label in self.rename_error_messages:
                    self.rename_error_messages = {
                        k: v for k, v in self.rename_error_messages.items() if k != old_label
                    }

    def vue_check_rename(self, info, *args):  # pragma: no cover
        old_label = info.get('old_label')
        new_label = info.get('new_label')
        is_subset = info.get('is_subset', False)

        # A spurious frontend event can deliver new_label as None or an empty
        # dict (a serialized InputEvent); those carry no name to validate.  Any
        # other non-string (e.g. a non-empty dict) is unexpected and is left to
        # raise downstream so the regression can be tracked down.
        if (old_label == new_label
                or new_label is None
                or (isinstance(new_label, dict) and not new_label)):
            self._reset_rename_error_messages(old_label)
            return

        # Track for revalidation when other renames complete
        self._pending_renames[old_label] = {'new_label': new_label, 'is_subset': is_subset}

        try:
            self._app.check_rename_availability(old_label, new_label, is_subset=is_subset)
        except ValueError as e:
            self.rename_error_messages = {**self.rename_error_messages, old_label: str(e)}
        else:
            if old_label in self.rename_error_messages:
                self.rename_error_messages = {
                    k: v for k, v in self.rename_error_messages.items() if k != old_label
                }

    def vue_rename_item(self, info, *args):  # pragma: no cover
        old_label = info.get('old_label')
        new_label = info.get('new_label')

        try:
            self.rename(old_label, new_label)
        except Exception as e:
            self.hub.broadcast(SnackbarMessage(f"Failed to rename: {repr(e)}",
                                               color='error', sender=self, traceback=e))
        else:
            self._reset_rename_error_messages(old_label)
            self.hub.broadcast(SnackbarMessage(f"Renamed '{old_label}' to '{new_label}'",
                                               color='info', sender=self))
            # Re-validate other pending renames in case they now conflict
            self._revalidate_pending_renames()

    def create_subset(self, subset_type):
        """
        Interactively create a new subset in the viewer.  This sets the app-wide subset
        selection to 'Create New' and selects the appropriate tool in this viewer's toolbar.

        Parameters
        ----------
        subset_type : str
            The type of subset to create.  Must be one of 'circle', 'rectangle', 'ellipse',
            'annulus', 'xrange', or 'yrange', and must be an available tool in this viewer.
        """
        # clear previous selection, finalize subsets, temporarily sets default tool
        self._viewer.toolbar.active_tool_id = None
        # set toolbar to the selection, will also set app-wide subset selection to "Create New"
        # NOTE: supports passing either the user-friendly name or the actual ID
        self._viewer.toolbar.select_tool(SUBSET_TOOL_IDS.get(subset_type, subset_type))

    def vue_create_subset(self, info, *args):
        self.create_subset(info.get('subset_type'))  # pragma: no cover

    def modify_subset(self, combination_mode, subset_type):
        """
        Interactively modify an existing subset in the viewer.  This sets the app-wide subset
        selection to the currently selected subset, mode to the selected combination_mode,
        and selects the appropriate tool in this viewer's toolbar.

        Parameters
        ----------
        combination_mode : str
            The combination mode to apply to the subset.  Must be one of 'replace', 'or', 'and',
            'xor', or 'andnot'.
        subset_type : str
            The type of subset to modify.  Must be one of 'circle', 'rectangle', 'ellipse',
            'annulus', 'xrange', or 'yrange', and must be an available tool in this viewer.
        """
        # future improvement: allow overriding layer.selected, with pre-validation
        if len(self.layer.selected) != 1:
            raise ValueError("Only one layer can be selected to modify subset.")
        if self.layer.selected[0] not in self.existing_subset_labels:
            raise ValueError("Selected layer is not a subset.")
        subset = self.layer.selected[0]

        # set tool first since that might default to "Create New"
        self._viewer.toolbar.select_tool(SUBSET_TOOL_IDS.get(subset_type, subset_type))
        # set subset selection to the subset to modify
        subset_grp = [sg for sg in self._app.data_collection.subset_groups if sg.label == subset]
        self.session.edit_subset_mode.edit_subset = subset_grp
        # set combination mode
        self.session.edit_subset_mode.mode = SUBSET_MODES.get(combination_mode)

    def vue_modify_subset(self, info, *args):
        self.modify_subset(info.get('combination_mode'),
                           info.get('subset_type'))  # pragma: no cover

    @observe('layer_selected')
    def _allow_resize_subset_in_viewer(self, event={}):
        # Needed during app initialization
        if not hasattr(self, 'layer'):
            return
        if not len(self.layer.selected):
            return

        subset_grp = [sg for sg in self._app.data_collection.subset_groups
                      if sg.label == self.layer.selected[0]]
        if len(subset_grp):
            subset = subset_grp[0]
            if isinstance(subset.subset_state, CompositeSubsetState):
                self.subset_resize_in_viewer_enabled = False
            else:
                self.subset_resize_in_viewer_enabled = True

    def resize_subset_in_viewer(self):
        """
        Enable resizing of an existing subset in the viewer.
        Detects the subset's ROI type and activates the corresponding
        selection tool pre-populated with the existing bounds for
        interactive resizing.
        """
        # future improvement: allow overriding layer.selected, with pre-validation
        if len(self.layer.selected) != 1:
            raise ValueError('Only one layer can be selected to resize subset.')
        if self.layer.selected[0] not in self.existing_subset_labels:
            raise ValueError('Selected layer is not a subset.')
        if not self.subset_resize_in_viewer_enabled:
            raise ValueError('Resizing is not supported for composite subsets.')

        subset_str = self.layer.selected[0]

        # set subset as the active/highlighted layer in data menu
        self.layer.selected = subset_str

        # get the subset group and extract the ROI
        subset_grp = [sg for sg in self._app.data_collection.subset_groups
                      if sg.label == subset_str]

        # Determine which tool to use based on the ROI type
        if len(subset_grp):
            subset = subset_grp[0]
            if isinstance(subset.subset_state, RoiSubsetState):
                roi = subset.subset_state.roi
            elif isinstance(subset.subset_state, RangeSubsetState):
                roi = XRangeROI(subset.subset_state.lo, subset.subset_state.hi)
            else:
                raise ValueError('Selected subset does not have a supported ROI.')

            # Map ROI types to tool IDs
            roi_tool_map = {RectangularROI: 'bqplot:rectangle',
                            CircularROI: 'bqplot:truecircle',
                            EllipticalROI: 'bqplot:ellipse',
                            CircularAnnulusROI: 'bqplot:circannulus',
                            XRangeROI: 'bqplot:xrange'}

            # Find the matching tool for this ROI type
            tool_id = None
            for roi_type, tid in roi_tool_map.items():
                if isinstance(roi, roi_type):
                    tool_id = tid
                    break

            if tool_id is None:
                raise NotImplementedError(
                    f'Resize not supported for {roi.__class__.__name__} subsets.')

            # Activate the appropriate tool
            self._viewer.toolbar.active_tool_id = None
            self._viewer.toolbar.select_tool(tool_id)

            # Set subset to edit and mode to replace
            self.session.edit_subset_mode.edit_subset = subset_grp
            self.session.edit_subset_mode.mode = ReplaceMode

            # Pre-populate the tool with the existing subset's ROI
            tool = self._viewer.toolbar.active_tool
            if tool and hasattr(tool, 'update_from_roi'):
                tool.update_from_roi(roi)
            else:
                raise RuntimeError(
                    f'Failed to activate {tool.__class__.__name__} '
                    f'for resizing {roi.__class__.__name__} subsets.')

    def vue_resize_subset_in_viewer(self, *args):
        self.resize_subset_in_viewer()  # pragma: no cover

    def view_info(self):
        """
        View info for the selected layer by opening either the metadata or subset plugin to the
        selected entry.
        """
        # future improvement: allow overriding layer.selected, with pre-validation
        if len(self.layer.selected) != 1:
            raise ValueError("Only one layer can be selected to view info.")
        if self.layer.selected[0] in self.existing_subset_labels:
            sp = self._viewer.jdaviz_helper.plugins.get('Subset Tools', None)
            if sp is None:  # pragma: no cover
                raise ValueError("subset tools plugin not available")
            sp._obj.subset.selected = self.layer.selected[0]
            sp.open_in_tray()
        else:
            mp = self._viewer.jdaviz_helper.plugins.get('Metadata', None)
            if mp is None:  # pragma: no cover
                raise ValueError("metadata plugin not available")
            mp.dataset.selected = self.layer.selected[0]
            mp.open_in_tray()

    def vue_view_info(self, *args):
        self.view_info()  # pragma: no cover

    def remove_from_viewer(self):
        """
        Remove the selected layers from the viewer.  For subset layers, this
        sets the visibility of the subset layer.  For data layers,
        this unloads the data from the viewer, but keeps it in the application or other viewers.
        """
        # future improvement: allow overriding layer.selected via *args, with pre-validation
        for layer in self.layer.selected:
            if layer in self.existing_subset_labels:
                self.set_layer_visibility(layer, visible=False)
            else:
                self._app.remove_data_from_viewer(self.viewer_id, layer)

    def vue_remove_from_viewer(self, *args):
        self.remove_from_viewer()  # pragma: no cover

    def remove_from_app(self):
        """
        Remove the selected layers from the entire app and all viewers.
        """
        # future improvement: allow overriding layer.selected via *args, with pre-validation
        removed_components = set()
        selected_layers = (self.layer.selected if isinstance(self.layer.selected, (list, tuple))
                           else [self.layer.selected])
        for layer in selected_layers:
            if layer in self.existing_subset_labels:
                for sg in self._app.data_collection.subset_groups:
                    if sg.label == layer:
                        self._app.data_collection.remove_subset_group(sg)
                        self.layer._update_items()
                        break
            elif self._is_spectral_line_component(layer):
                component = self._app.data_collection[layer].meta.get(
                    '_spectral_line_component')
                if component is None:
                    raise ValueError(f"Cannot determine the spectral-line component for '{layer}'")
                if component in removed_components:
                    continue
                self._app.get_tray_item_from_name('g-spectral-lines').remove_component(component)
                removed_components.add(component)
            else:
                self._app.data_item_remove(layer)

    def vue_remove_from_app(self, *args):
        self.remove_from_app()  # pragma: no cover

    def vue_open_orientation_plugin(self, *args):
        op = self._viewer.jdaviz_helper.plugins.get('Orientation', None)
        if op is None:  # pragma: no cover
            raise ValueError("orientation plugin not available")
        op.open_in_tray()
