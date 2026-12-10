import re
from collections import Counter
from functools import cached_property
from pathlib import Path

import astropy.units as u
from astropy.io import fits
from astropy.table import QTable
from traitlets import Any, Bool, List, Unicode, observe

from jdaviz.core.events import NewViewerMessage
from jdaviz.core.registries import loader_importer_registry, viewer_registry
from jdaviz.core.loaders.resolvers import find_matching_resolver
from jdaviz.core.loaders.importers import BaseImporterToDataCollection
from jdaviz.core.loaders.importers.source_catalog.row_link import get_catalog_row_link_manager
from jdaviz.core.template_mixin import ViewerSelectCreateNew, with_spinner
from jdaviz.core.user_api import ImporterUserApi
from jdaviz.utils import PRIHDR_KEY, in_dec_comps, in_ra_comps


__all__ = ['MOSImporter']


_SPECTRUM_1D_PATTERN = re.compile(r'_(?:x|c)1d\.fit(?:s)?(?:\.gz)?$', re.IGNORECASE)
_SPECTRUM_2D_PATTERN = re.compile(r'_(?:s2d|cal)\.fit(?:s)?(?:\.gz)?$', re.IGNORECASE)
_IMAGE_PATTERN = re.compile(r'_i2d\.fit(?:s)?(?:\.gz)?$', re.IGNORECASE)
_CAT_PATTERN = re.compile(r'_cat\.(?:ecsv(?:\.gz)?|csv|fit(?:s)?)$', re.IGNORECASE)
_IGNORE_PATTERN = re.compile(r'(?:manifest\.html|readme(?:\.md|\.txt)?)$', re.IGNORECASE)
_FITS_PATTERN = re.compile(r'\.fit(?:s)?(?:\.gz)?$', re.IGNORECASE)

# each supported MOS product maps onto an existing importer and viewer type
# the keys are also used as the prefixes for the viewer selection
_MOS_PRODUCTS = {
    'spectrum1d': {'pattern': _SPECTRUM_1D_PATTERN,
                   'format': '1D Spectrum',
                   'viewer_label': '1D Spectrum',
                   'viewer_reference': 'spectrum-1d-viewer',
                   'viewer_traitlet_prefix': 'viewer_1d'},
    'spectrum2d': {'pattern': _SPECTRUM_2D_PATTERN,
                   'format': '2D Spectrum',
                   'viewer_label': '2D Spectrum',
                   'viewer_reference': 'spectrum-2d-viewer',
                   'viewer_traitlet_prefix': 'viewer_2d'},
    'image': {'pattern': _IMAGE_PATTERN,
              'format': 'Image',
              'viewer_label': 'Image',
              'viewer_reference': 'imviz-image-viewer',
              'viewer_traitlet_prefix': 'viewer_image'},
    'catalog': {'pattern': _CAT_PATTERN,
                'format': 'Source Catalog',
                'viewer_label': 'Source Catalog Table',
                'viewer_reference': 'source-catalog-table-viewer',
                'viewer_traitlet_prefix': 'viewer_catalog'},
}

_MAX_DEPTH = 3

# separators allowed between the directory name and the remainder of a filename
_LABEL_SEPARATORS = '_-.'

# data label suffix for the source catalog built from the imported data
_CATALOG_FROM_INPUT_SUFFIX = '_catalog'


def _source_id(value):
    return str(value).strip() if value is not None else None


def _metadata_value(metadata, key):
    header = metadata.get('header', {})
    primary = metadata.get(PRIHDR_KEY, {})
    return metadata.get(key, header.get(key, primary.get(key)))


def _iter_input_files(dir_path):
    """
    Yield the path and product type for every non-hidden file sorted by path.
    """

    def _product_type(filename):
        """
        Classify the file if supported by MOS.
        """
        if _IGNORE_PATTERN.search(filename):
            return 'ignore'
        for product_type, product in _MOS_PRODUCTS.items():
            if product['pattern'].search(filename):
                return product_type
        return None

    def _walk(directory, depth):
        for path in sorted(directory.iterdir()):
            # skip symlinks to mimic rglob
            if path.is_dir() and not path.is_symlink():
                if depth < _MAX_DEPTH:
                    yield from _walk(path, depth + 1)
            # skip hidden files and directories
            elif not path.name.startswith('.') and path.is_file():
                yield path

    count = 0
    for path in _walk(dir_path, 1):
        yield path, _product_type(path.name)
        count += 1


def _check_header(path):
    """
    Cheaply check whether ``path`` could be loaded as any of the supported MOS
    products (image, catalog, 1D spectrum, 2D spectrum) by inspecting only the
    FITS headers. Returns an error string if the file can be ruled out, otherwise
    an empty string. This errs on the side of considering a file valid.
    """
    if not _FITS_PATTERN.search(path.name):
        # non-FITS products (ecsv/csv catalogs) are cheap enough to load later
        return ''

    try:
        with fits.open(path, memmap=True, lazy_load_hdus=True) as hdul:
            for hdu in hdul:
                header = hdu.header
                if header.get('XTENSION', '').strip() in ('BINTABLE', 'TABLE'):
                    return ''
                if header.get('NAXIS', 0) >= 1:
                    return ''
    except Exception as e:  # nosec
        return f"MOS file is not readable as FITS: {path.name} ({e})"

    return f"MOS file does not contain any table or array data: {path.name}"


@loader_importer_registry('MOS')
class MOSImporter(BaseImporterToDataCollection):
    template_file = __file__, "./mos.vue"
    parser_preference = ['fits', 'asdf', 'specutils.Spectrum']
    allow_directory_input = True

    # ``product_types`` lists the keys of ``_MOS_PRODUCTS`` that are
    # present (and so which viewer selections apply)
    # ``product_items`` adds the labels/counts shown in the UI
    product_types = List([]).tag(sync=True)
    product_items = List([]).tag(sync=True)

    # automatic extraction of 2D spectra is opt-in
    auto_extract_2d = Bool(False).tag(sync=True)

    # per-product-type viewer selection/creation
    viewer_1d_items = List([]).tag(sync=True)
    viewer_1d_selected = Any([]).tag(sync=True)
    viewer_1d_create_new_items = List([]).tag(sync=True)
    viewer_1d_create_new_selected = Unicode().tag(sync=True)
    viewer_1d_label_value = Unicode().tag(sync=True)
    viewer_1d_label_default = Unicode().tag(sync=True)
    viewer_1d_label_auto = Bool(True).tag(sync=True)
    viewer_1d_label_invalid_msg = Unicode().tag(sync=True)

    viewer_2d_items = List([]).tag(sync=True)
    viewer_2d_selected = Any([]).tag(sync=True)
    viewer_2d_create_new_items = List([]).tag(sync=True)
    viewer_2d_create_new_selected = Unicode().tag(sync=True)
    viewer_2d_label_value = Unicode().tag(sync=True)
    viewer_2d_label_default = Unicode().tag(sync=True)
    viewer_2d_label_auto = Bool(True).tag(sync=True)
    viewer_2d_label_invalid_msg = Unicode().tag(sync=True)

    viewer_image_items = List([]).tag(sync=True)
    viewer_image_selected = Any([]).tag(sync=True)
    viewer_image_create_new_items = List([]).tag(sync=True)
    viewer_image_create_new_selected = Unicode().tag(sync=True)
    viewer_image_label_value = Unicode().tag(sync=True)
    viewer_image_label_default = Unicode().tag(sync=True)
    viewer_image_label_auto = Bool(True).tag(sync=True)
    viewer_image_label_invalid_msg = Unicode().tag(sync=True)

    viewer_catalog_items = List([]).tag(sync=True)
    viewer_catalog_selected = Any([]).tag(sync=True)
    viewer_catalog_create_new_items = List([]).tag(sync=True)
    viewer_catalog_create_new_selected = Unicode().tag(sync=True)
    viewer_catalog_label_value = Unicode().tag(sync=True)
    viewer_catalog_label_default = Unicode().tag(sync=True)
    viewer_catalog_label_auto = Bool(True).tag(sync=True)
    viewer_catalog_label_invalid_msg = Unicode().tag(sync=True)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        # each product type gets its own viewer selection/creation component so
        # that incompatible data are never sent to the wrong viewer
        for product_type, product in _MOS_PRODUCTS.items():
            setattr(self, product['viewer_traitlet_prefix'],
                    self._init_product_viewer(product_type))

        counts = Counter(f['product_type'] for f in self.mos_files)
        self.product_types = [product_type for product_type in _MOS_PRODUCTS
                              if counts[product_type]]
        self.product_items = [{'label': _MOS_PRODUCTS[product_type]['format'],
                               'product_type': product_type,
                               'count': counts[product_type]}
                              for product_type in self.product_types]

        # every file gets its own data-label, built from a common prefix
        self.data_label_is_prefix = True
        self.data_label_suffices = [f"_{f['suffix']}" for f in self.mos_files]
        if 'catalog' not in self.product_types:
            # a source catalog is built from the imported data (if possible)
            self.data_label_suffices = self.data_label_suffices + [_CATALOG_FROM_INPUT_SUFFIX]
        self.data_label.default = self.default_data_label_prefix

    def _init_product_viewer(self, product_type):
        """
        Helper function used to create ViewerSelect components for each product type.
        """
        product = _MOS_PRODUCTS[product_type]
        viewer_traitlet_prefix = product['viewer_traitlet_prefix']
        viewer_select = ViewerSelectCreateNew(self,
                                              f'{viewer_traitlet_prefix}_items',
                                              f'{viewer_traitlet_prefix}_selected',
                                              f'{viewer_traitlet_prefix}_create_new_items',
                                              f'{viewer_traitlet_prefix}_create_new_selected',
                                              f'{viewer_traitlet_prefix}_label_value',
                                              f'{viewer_traitlet_prefix}_label_default',
                                              f'{viewer_traitlet_prefix}_label_auto',
                                              f'{viewer_traitlet_prefix}_label_invalid_msg',
                                              multiselect='viewer_multiselect',
                                              default_mode='empty')

        setattr(self, f'{viewer_traitlet_prefix}_create_new_items',
                [{'label': product['viewer_label'],
                  'reference': product['viewer_reference']}])

        viewer_cls = viewer_registry.members.get(product['viewer_reference']).get('cls')
        viewer_select.add_filter(lambda viewer: isinstance(viewer, viewer_cls))
        viewer_select.select_default()
        return viewer_select

    @staticmethod
    def _get_supported_viewers():
        # the 1D spectra viewer component is required to be present
        # for the input directory to be considered valid
        return [{'label': _MOS_PRODUCTS['spectrum1d']['viewer_label'],
                 'reference': _MOS_PRODUCTS['spectrum1d']['viewer_reference']}]

    @observe('data_label_invalid_msg', 'viewer_label_invalid_msg',
             'viewer_2d_label_invalid_msg', 'viewer_image_label_invalid_msg',
             'viewer_catalog_label_invalid_msg')
    def _set_import_disabled(self, change={}):
        super()._set_import_disabled(change)
        if self.import_disabled_msg:
            return

        for viewer_select in self._viewer_select_by_product_type.values():
            if viewer_select.create_new.selected and viewer_select.new_label.invalid_msg:
                self.import_disabled_msg = viewer_select.new_label.invalid_msg
                return

    def _check_is_valid(self):
        """
        Checks if the input is a valid MOS directory.

        The output of this method is wrapped by the IsValidWrapper
        helper class that converts the string to an inverted boolean,
        i.e. empty string => True, non-empty string => False
        since the string (when filled) carries error information.
        Furthermore, the actual 'is_valid' check is handled by the ValidatorMixin
        that wraps the check in a try/except statement so that individual
        '_check_is_valid' calls no longer need to catch potential failures.
        """
        if self._app.config not in ['deconfigged', 'generalized jdaviz']:
            # NOTE: temporary during deconfig process
            return "MOS importer is only supported in generalized jdaviz."

        if not self._app.state.dev_mos_loader:
            return "MOS importer is only supported in dev mode."

        input_path = self._input_path

        if input_path is None:
            return 'MOS importer input must be a directory.'

        # don't attempt to parse directories in the file input
        # when single-clicking on '..' to go up a directory
        if input_path.name == '..':
            return 'MOS importer input must not end with "..".'

        if not input_path.is_dir():
            return 'MOS importer input must be a directory.'

        # to be valid, the directory must contain at least one 1D spectrum
        # and no extraneous/invalid files
        has_spectrum_1d = False
        paths = []
        for path, product_type in _iter_input_files(input_path):
            if product_type is None:
                return f"Input directory contains unsupported MOS file: {path.name}"
            if product_type == 'spectrum1d':
                has_spectrum_1d = True
            if product_type != 'ignore':
                paths.append(path)

        if not has_spectrum_1d:
            return 'Input directory does not contain any MOS 1D spectra matching *_x1d.fits.'

        for path in paths:
            err = _check_header(path)
            if err:
                return err

        return ''

    @property
    def user_api(self):
        expose = ['viewer_1d', 'viewer_2d', 'viewer_image', 'viewer_catalog', 'auto_extract_2d']
        user_api = ImporterUserApi(self, expose)
        # remove the default 'viewer' and 'viewer_label' attributes from the user API
        for attr in ('viewer', 'viewer_label'):
            if hasattr(self, attr):
                user_api._expose.remove(attr)
        return user_api

    @property
    def _input_path(self):
        """
        Expand input into a `~pathlib.Path` or None if the input can't
        be interpreted as a filesystem path.
        """
        try:
            return Path(self.input).expanduser().resolve()
        except (TypeError, ValueError, RuntimeError):
            return None

    @cached_property
    def mos_files(self):
        """
        Sorted list of dicts describing every importable MOS product in the input directory.
        ``product_types`` and ``product_items`` are per-product-type summaries of this list
        that are synced to the UI.

        Cached because the method walks the input directory and is read several
        times (in ``__init__`` and again on import).
        """
        input_path = self._input_path
        if input_path is None or not input_path.is_dir():
            return []

        dir_name = input_path.name

        def _label_suffix(filename):
            """
            Build the per-file data label suffix by stripping any compression extension
            and, since the directory name is the default data label prefix, any leading
            directory name to avoid duplication in the data label.
            """
            if filename.lower().endswith('.gz'):
                filename = Path(filename).stem
            suffix = str(Path(filename).stem)
            # only strip at a separator boundary so that partial matches (e.g.
            # directory 'jw01' and file 'jw01538_...') are left intact
            if (dir_name and len(suffix) > len(dir_name)
                    and suffix.startswith(dir_name)
                    and suffix[len(dir_name)] in _LABEL_SEPARATORS):
                stripped = suffix[len(dir_name):].lstrip(_LABEL_SEPARATORS)
                if stripped:
                    suffix = stripped
            return suffix

        return [{'path': path,
                 'product_type': product_type,
                 'format': _MOS_PRODUCTS[product_type]['format'],
                 'suffix': _label_suffix(path.name)}
                for path, product_type in _iter_input_files(input_path)
                if product_type in _MOS_PRODUCTS]

    @property
    def _viewer_select_by_product_type(self):
        """
        Viewer selection/creation component for each product type in the input
        directory, plus the source catalog which, if not in the input directory,
        is built from the imported data.
        """
        return {product_type: getattr(self, product['viewer_traitlet_prefix'])
                for product_type, product in _MOS_PRODUCTS.items()
                if product_type in self.product_types or product_type == 'catalog'}

    @property
    def targets(self):
        return [{'type': 'viewer',
                 'icon': 'mdi-window-maximize',
                 'label': _MOS_PRODUCTS[product_type]['viewer_label']}
                for product_type in self._viewer_select_by_product_type]

    @property
    def default_data_label_prefix(self):
        # default to the name of the directory being imported
        input_path = self._input_path
        name = input_path.name if input_path is not None else ''
        return name if name else 'MOS'

    @property
    def output(self):
        return self.input

    def _resolve_viewers(self, viewer_select):
        """
        Resolve a viewer selection component into a list of existing viewer labels,
        creating the requested new viewer (once) if applicable.

        TODO: this code (for creating a new viewer) is quite similar to code in
          add_results_from_plugin in template_mixin.py. Follow-up work should
          implement logic to avoid this duplication.
        """
        if viewer_select.create_new.selected:
            if viewer_select.new_label.invalid_msg:
                raise ValueError(viewer_select.new_label.invalid_msg)

            viewer_reference = viewer_select.create_new.selected_item.get('reference')
            viewer_label = viewer_select.new_label.value.strip()
            viewer_cls = viewer_registry.members.get(viewer_reference).get('cls')
            self._app._on_new_viewer(NewViewerMessage(viewer_cls, data=None, sender=self.app),
                                     vid=viewer_label,
                                     name=viewer_label,
                                     open_data_menu_if_empty=False)

            # subsequent files of this product type go into the viewer just created
            viewer_select.create_new.selected = ''
            viewer_select.selected = [viewer_label]

        selected = viewer_select.selected
        return list(selected) if isinstance(selected, (list, tuple)) else [selected]

    def _report_import_summary(self, failures):
        """
        Summarize the import in a single popup/banner. Individual failures have already
        been reported (with their tracebacks) as they happened.
        """
        n_files = len(self.mos_files)
        if len(failures):
            self._loader_message(f"{len(failures)} of {n_files} files could not be imported "
                                 f"({', '.join(failures)}).",
                                 color='warning', history=True, popup=True)
        else:
            self._loader_message(f"{n_files} files imported.", color='success')

    def _select_first_catalog_row(self, catalogs, viewer_labels):
        if not catalogs:
            return
        catalog = catalogs[0]
        for viewer_label in viewer_labels:
            self._app.add_data_to_viewer(viewer_label, catalog.label, clear_other_data=True)
            viewer = self._app.get_viewer(viewer_label)
            viewer.widget_table.checked = []
            if catalog.size:
                viewer.toolbar.active_tool_id = 'jdaviz:table_row_select'
                viewer.widget_table.checked = [0]

    def _populate_catalog_associations(self, imported_data, viewers_by_product_type):
        """Associate imported products by source ID, never by file or row order."""
        if not imported_data['catalog']:
            return
        manager = get_catalog_row_link_manager(self._app)
        for catalog in imported_data['catalog']:
            ids = [_source_id(value) if catalog.meta['_mos_has_source_ids'] else None
                   for value in catalog['ID']]
            rows_by_product = {}
            matched_spectra = [[] for _ in ids]
            unmatched = []
            for product_type in ('spectrum1d', 'spectrum2d'):
                rows = [[] for _ in ids]
                for data in imported_data[product_type]:
                    sid = _source_id(_metadata_value(data.meta, 'SOURCEID'))
                    matches = [i for i, row_id in enumerate(ids) if sid is not None
                               and sid == row_id]
                    if not matches:
                        unmatched.append(data.label)
                    for i in matches:
                        rows[i].append(data.label)
                        matched_spectra[i].append(data)
                rows_by_product[product_type] = rows

            images = imported_data['image']
            image_rows = [[] for _ in ids]
            for image in images:
                sid = _source_id(_metadata_value(image.meta, 'SOURCEID'))
                for i, row_id in enumerate(ids):
                    if sid is not None:
                        matches = sid == row_id
                    elif len(images) == 1:
                        matches = True
                    else:
                        key = ('PUPIL' if _metadata_value(image.meta, 'INSTRUME') == 'NIRISS'
                               else 'FILTER')
                        matches = any(
                            _metadata_value(image.meta, key) is not None
                            and _metadata_value(image.meta, key) ==
                            _metadata_value(spectrum.meta, key)
                            for spectrum in matched_spectra[i])
                    if matches:
                        image_rows[i].append(image.label)
            rows_by_product['image'] = image_rows

            manager.set_viewer_data_columns(
                catalog.label,
                {viewer: rows_by_product[product_type]
                 for product_type in rows_by_product
                 for viewer in viewers_by_product_type.get(product_type, [])})
            if unmatched:
                self._loader_message(
                    f"No matching source ID in '{catalog.label}' for: {', '.join(unmatched)}.",
                    color='warning')

    def _import_file(self, file_info, data_label_prefix, failures, imported_data):
        """
        Import a single MOS product by deferring to the existing single-file
        importer for its format, tracking failures and (per-viewer) the labels of
        the entries that were successfully imported.
        """
        filename = file_info['path'].name
        product_type = file_info['product_type']
        data_label = f"{data_label_prefix}_{file_info['suffix']}"
        kwargs = {}
        if product_type == 'spectrum2d':
            # MOS products are expected to provide their own 1D spectra, so
            # extraction is skipped unless explicitly requested by the user
            kwargs['auto_extract'] = self.auto_extract_2d
            if self.auto_extract_2d:
                # we want to auto-extract on import but not add to
                # viewers until an active row selection is made
                kwargs['ext_viewer'] = []

        importer = None
        try:
            # Use find_matching_resolver to get the correct resolver for the file,
            resolver = find_matching_resolver(
                self._app,
                str(file_info['path']),
                resolver='file',
                format=file_info['format'])

            # access the importer directly so that its banner messages can be collected
            importer = resolver.importer._obj

            # Apply any other kwargs (similar to using .load() with kwargs)
            importer._apply_kwargs({
                'data_label': data_label,
                'viewer': [],
                **kwargs})
            if product_type == 'catalog':
                id_columns = {name.lower(): name for name in importer.input_as_table.colnames}
                for name in ('label', 'id', 'source_id', 'sourceid'):
                    if name in id_columns:
                        importer.col_id.selected = id_columns[name]
                        break
            previous_data = {data.label: data for data in self._app.data_collection}
            resolver.load()

        except Exception as e:  # nosec
            failures.append(filename)
            self._loader_message(f"Failed to import '{filename}': {e}",
                                 color='error', traceback=e)
        else:
            loaded = [data for data in self._app.data_collection
                      if previous_data.get(data.label) is not data]
            products = [data for data in loaded
                        if data.meta.get('_importer') == importer.__class__.__name__
                        and not (product_type == 'spectrum2d'
                                 and data.meta.get('_data_type') == '1D Spectrum')]
            imported_data[product_type].extend(products)
            if product_type == 'catalog':
                for data in products:
                    data.meta['_mos_has_source_ids'] = (
                        importer.col_id.selected != 'Default (index)')
            elif product_type == 'spectrum2d' and self.auto_extract_2d and products:
                extracted = [data for data in loaded
                             if data.meta.get('_importer') == importer.__class__.__name__
                             and data.meta.get('_data_type') == '1D Spectrum']
                for data in extracted:
                    for key in ('SOURCEID', 'INSTRUME', 'FILTER', 'PUPIL'):
                        value = _metadata_value(products[0].meta, key)
                        if value is not None:
                            data.meta.setdefault(key, value)
                imported_data['extracted1d'].extend(extracted)
        finally:
            if importer is not None:
                self.loader_message_items = self.loader_message_items + [
                    {**m, 'text': f"{filename}: {m['text']}"}
                    for m in importer.loader_message_items]

    @staticmethod
    def _get_meta_coord(meta, preferred_key, matches_coord):
        """
        Return the value of ``preferred_key`` in ``meta`` as a float, falling back on
        the first key accepted by ``matches_coord`` whose value can be interpreted as
        a float. Returns None if no suitable value is found.
        """
        candidates = [preferred_key] + [key for key in meta
                                        if key != preferred_key and
                                        matches_coord(str(key).lower())]
        for key in candidates:
            try:
                return float(meta[key])
            except (KeyError, TypeError, ValueError):
                continue
        return None

    def _build_catalog_from_input(self, imported_data):
        """
        Build a source catalog from the metadata of the newly imported entries.

        One row per unique source ID. Source ID from the 'SOURCEID' key word, RA
        and DEC from 'SRCRA' and 'SRCDEC' with fallbacks to other RA/DEC keywords.
        Positions are assumed to be in degrees.

        Returns
        -------
        `~astropy.table.QTable` or None
            None if no entry provides both a source ID and a sky position.
        """
        labels = {data.label for products in imported_data.values() for data in products}

        # keyed by source ID so that each source appears only once, in import order
        positions = {}
        for data in self._app.data_collection:
            if data.label not in labels:
                continue

            source_id = data.meta.get('SOURCEID')
            if source_id is None or source_id in positions:
                continue

            ra = self._get_meta_coord(data.meta, 'SRCRA', in_ra_comps)
            dec = self._get_meta_coord(data.meta, 'SRCDEC', in_dec_comps)
            if ra is None or dec is None:
                continue

            positions[source_id] = (ra, dec)

        if len(positions) == 0:
            return None

        ras, decs = zip(*positions.values())
        return QTable({'ID': list(positions.keys()),
                       'RA': ras * u.deg,
                       'DEC': decs * u.deg})

    def _load_catalog_from_input(self, imported_data, data_label_prefix):
        """
        Build and load a source catalog from the imported entries.
        """
        try:
            catalog = self._build_catalog_from_input(imported_data)
            if catalog is None:
                return

            data_label = f"{data_label_prefix}{_CATALOG_FROM_INPUT_SUFFIX}"
            previous = next((data for data in self._app.data_collection
                             if data.label == data_label), None)
            self._app._jdaviz_helper.load(catalog,
                                          format='Source Catalog',
                                          data_label=data_label,
                                          viewer=[],
                                          col_ra='RA', col_dec='DEC', col_id='ID')
            data = self._app.data_collection[data_label]
            if data is previous:
                raise ValueError(f"Source catalog '{data_label}' was not loaded.")
            data.meta['_mos_has_source_ids'] = True
            return data
        except Exception as e:  # nosec
            self._loader_message(f"Failed to build source catalog from imported data: {e}",
                                 color='warning', traceback=e)

    @with_spinner('import_spinner')
    def __call__(self):
        if self.data_label_invalid_msg:
            raise ValueError(self.data_label_invalid_msg)

        # Resolve viewer references before creating association columns.
        viewers_by_product_type = {
            product_type: self._resolve_viewers(viewer_select)
            for product_type, viewer_select in self._viewer_select_by_product_type.items()
            if product_type in self.product_types
        }

        self._clear_loader_messages()
        failures = []
        data_label_prefix = self.data_label_value.strip()

        imported_data = {product_type: [] for product_type in _MOS_PRODUCTS}
        imported_data['extracted1d'] = []

        # avoid overwhelming the user with popups from every file. Messages are still logged
        # to the history and the individual importers' banners are collected in this banner.
        snackbar_queue = self._app.state.snackbar_queue
        suppress_popups = snackbar_queue.suppress_popups
        snackbar_queue.suppress_popups = True
        try:
            with self._app._jdaviz_helper.batch_load():
                for file_info in self.mos_files:
                    self._import_file(file_info, data_label_prefix, failures, imported_data)

            def finish_import():
                imported_data['spectrum1d'].extend(imported_data.pop('extracted1d'))
                if 'catalog' not in self.product_types:
                    catalog = self._load_catalog_from_input(imported_data, data_label_prefix)
                    if catalog is not None:
                        imported_data['catalog'].append(catalog)
                        viewers_by_product_type['catalog'] = self._resolve_viewers(
                            self.viewer_catalog)
                self._populate_catalog_associations(imported_data, viewers_by_product_type)
                self._select_first_catalog_row(
                    imported_data['catalog'], viewers_by_product_type.get('catalog', []))
                self._report_import_summary(failures)

            self._app._jdaviz_helper._run_after_batch_load(finish_import)
        finally:
            snackbar_queue.suppress_popups = suppress_popups
