import warnings

import asdf
import numpy as np
from astropy import units as u
from astropy.io import fits
from astropy.nddata import NDData, CCDData
from astropy.utils.exceptions import AstropyWarning
from astropy.wcs import WCS
from glue.core.data import Component, Data
from gwcs import WCS as GWCS
from specutils import Spectrum
from stdatamodels import asdf_in_fits
from traitlets import Bool, List, Any, Unicode, observe

from jdaviz.core.template_mixin import (SelectFileExtensionComponent,
                                        DatasetSelect,
                                        SelectPluginComponent)

from jdaviz.core.loaders.importers import BaseImporterToDataCollection
from jdaviz.core.registries import loader_importer_registry
from jdaviz.core.user_api import ImporterUserApi
from jdaviz.utils import wcs_is_spectral, hst_obstype

from jdaviz.utils import (
    PRIHDR_KEY, in_dec_comps, in_ra_comps, standardize_metadata, standardize_roman_metadata,
    _try_gwcs_to_fits_sip, create_data_hash
)

try:
    from roman_datamodels import datamodels as rdd
except ImportError:
    HAS_ROMAN_DATAMODELS = False
else:
    HAS_ROMAN_DATAMODELS = True

MAX_N_SLICE = 16
roman_extensions = ['data', 'err', 'dq', 'var_poisson']

__all__ = ['ImageImporter', '_spatial_assign_component_type']


def _spatial_assign_component_type(comp_id, comp, units, physical_type):
    if comp_id.startswith('Pixel Axis'):
        physical_type = 'pixel'
        return f'{comp_id[-2]}:pixel'

    if in_ra_comps(comp_id) and physical_type == 'angle':
        return f'RA:{physical_type}'
    elif in_dec_comps(comp_id) and physical_type == 'angle':
        return f'DEC:{physical_type}'

    return physical_type


@loader_importer_registry('Image')
class ImageImporter(BaseImporterToDataCollection):
    template_file = __file__, "./image.vue"

    # HDUList-specific options
    input_has_extensions = Bool(False).tag(sync=True)
    extension_items = List().tag(sync=True)
    extension_selected = Any().tag(sync=True)
    extension_multiselect = Bool(True).tag(sync=True)

    # Data-association
    parent_items = List().tag(sync=True)
    parent_selected = Any().tag(sync=True)

    # Use FITS approximation instead of original image GWCS
    gwcs_to_fits_sip = Bool(False).tag(sync=True)

    # Alignment options
    align_by_items = List().tag(sync=True)
    align_by_selected = Unicode().tag(sync=True)

    # user-settable option to treat the data_label as prefix and append the extension later
    data_label_as_prefix = Bool(False).tag(sync=True)
    # whether the current data_label should be treated as a prefix
    # either based on user-setting above or current extension selection
    data_label_is_prefix = Bool(False).tag(sync=True)
    # suffices that will be applied to the prefix (read-only)
    data_label_suffices = List().tag(sync=True)

    # if orientation plugin exists or create new viewer selection is an Image
    # viewer, expose options to align by pixels or WCS.
    expose_align_by_options = Bool(True).tag(sync=True)

    # message shown in place of viewer selection for data that will be parented
    # (and therefore follows the viewer(s) of its parent)
    parenting_msg = Unicode().tag(sync=True)
    # if parented, hide/disable viewer selection
    hide_viewer_select = Bool(False).tag(sync=True)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        self.parent = DatasetSelect(self, 'parent_items', 'parent_selected',
                                    multiselect=None, manual_options=['Auto', 'None'])
        self.parent.add_filter('is_image', 'not_from_plugin', self._no_self_parenting)
        self.parent.selected = 'Auto'

        self.align_by = SelectPluginComponent(self,
                                              items='align_by_items',
                                              selected='align_by_selected',
                                              manual_options=['Pixels', 'WCS'])

        align_plg = self._app._jdaviz_helper.plugins.get('Orientation', None)
        if align_plg is not None:
            self.expose_align_by_options = True
            self.align_by.selected = align_plg.align_by.selected
        else:
            if self.viewer_create_new_selected == 'Image':
                self.expose_align_by_options = True
            else:
                self.expose_align_by_options = False
                self.align_by.selected = 'Pixels'

        input = self.input
        if isinstance(input, fits.hdu.image.ImageHDU):
            input = fits.HDUList([input])

        input_is_roman_imagemodel = (
            HAS_ROMAN_DATAMODELS and isinstance(input, rdd.DataModel)
        )
        input_is_roman_asdf = (
            isinstance(input, asdf.AsdfFile) and
            'roman' in input.tree
        )

        input_is_3d_array = isinstance(input, np.ndarray) and input.ndim == 3
        self.input_has_extensions = any((
            isinstance(input, fits.HDUList),
            input_is_roman_imagemodel,
            input_is_roman_asdf,
            input_is_3d_array
        ))
        if self.input_has_extensions:
            if isinstance(input, fits.HDUList):
                filters = [_validate_fits_image2d]
                ext_options = [{'label': f"{index}: [{hdu.name},{hdu.ver}]",
                                'name': hdu.name,
                                'ver': hdu.ver,
                                'name_ver': f"{hdu.name},{hdu.ver}",
                                'index': index,
                                'data_hash': create_data_hash(getattr(hdu, 'data', None)),
                                'obj': hdu}
                               for index, hdu in enumerate(input)]
            elif input_is_roman_asdf:
                filters = [_validate_asdf_image_ext]
                ext_options = [{'label': key,
                                'name': key,
                                'ver': None,
                                'name_ver': key,
                                'index': index,
                                # note: obj contains the whole AsdfFile object:
                                'obj': input,
                                'data_hash': input.tree['roman']['meta']['filename'] + f"[{key}]"}
                               for index, key in enumerate(input['roman'].keys())]
            elif input_is_roman_imagemodel:

                filters = [_validate_roman_imagemodel_ext]
                ext_options = [{'label': key,
                                'name': key,
                                'ver': None,
                                'name_ver': key,
                                'index': index,
                                'obj': input,  # note: obj contains all extensions here
                                'data_hash': input.meta.filename + f"[{key}]"}
                               for index, key in enumerate(input.keys())]
            elif input_is_3d_array:
                # Handle 3D numpy arrays as multiple 2D slices
                n_slices = min(input.shape[0], MAX_N_SLICE)
                if input.shape[0] > MAX_N_SLICE:
                    warnings.warn(f'Only the first {MAX_N_SLICE} will be loaded.'
                                  'If applicable, use \'3D Spectrum\' instead.',
                                  UserWarning)
                filters = []  # No filtering needed for array slices
                ext_options = [{'label': f"slice {i}",
                                'name': f"slice-{i}",
                                'ver': None,
                                'name_ver': f"slice-{i}",
                                'index': i,
                                'data_hash': create_data_hash(input[i, :, :]),
                                'obj': input[i, :, :]}
                               for i in range(n_slices)]
            else:
                raise NotImplementedError()

            self.extension = SelectFileExtensionComponent(self,
                                                          items='extension_items',
                                                          selected='extension_selected',
                                                          multiselect='extension_multiselect',
                                                          manual_options=ext_options,
                                                          filters=filters)

            # changing selected extension will call _set_default_data_label
            if input_is_roman_asdf or input_is_roman_imagemodel:
                # default extension for Roman images should be 'data'
                self.extension.selected = (
                    ['data'] if 'data' in self.extension.choices
                    else [self.extension.choices[0]]
                )
            else:
                self.extension.selected = [self.extension.choices[0]]
            self.data_hashes = self.extension.data_hashes
            self.hash_map_to_label = dict(zip(self.extension.data_hashes, self.extension.labels))
        else:
            self._set_default_data_label()

    def _get_supported_viewers(self):
        if self.config == 'rampviz':
            return [{'label': 'level-2', 'reference': 'imviz-image-viewer'}]
        return [{'label': 'Image', 'reference': 'imviz-image-viewer'}]

    @property
    def user_api(self):
        expose = ['parent', 'data_label_as_prefix', 'gwcs_to_fits_sip', 'align_by']
        if self.input_has_extensions:
            expose += ['extension']
        return ImporterUserApi(self, expose)

    @property
    def import_confidence_score(self):
        if isinstance(self.input, fits.HDUList):
            # an HDUList with valid image extensions should default to an image,
            # even if it also contains table extensions
            return 2
        return 0

    def _check_is_valid(self):
        """
        Checks if the input is a valid image data object.

        The output of this method is wrapped by the IsValidWrapper
        helper class that converts the string to an inverted boolean,
        i.e. empty string => True, non-empty string => False
        since the string (when filled) carries error information.
        Furthermore, the actual 'is_valid' check is handled by the ValidatorMixin
        that wraps the check in a try/except statement so that individual
        '_check_is_valid' calls no longer need to catch potential failures.
        """
        # generalized jdaviz isn't the valid config name, but we can
        # drop it here for the string output.
        accepted_configs = ['imviz', 'mastviz', 'cubeviz', 'rampviz', 'generalized jdaviz']
        if self._app.config not in ['deconfigged'] + accepted_configs:
            # NOTE: temporary during deconfig process
            return f"image importer is only supported in {', '.join(accepted_configs)}."

        # Reject FITS files that look like light curves (have BinTableHDU with TIME column)
        if isinstance(self.input, fits.HDUList):
            for hdu in self.input:
                if isinstance(hdu, fits.BinTableHDU) and 'TIME' in hdu.columns.names:
                    return 'contains TIME column'

            # Some HST products share file suffixes/structure between imaging and
            # spectroscopic observations. The OBSTYPE header keyword is used to
            # delineate between the two.
            if hst_obstype(self.input) == 'spectroscopic':
                return 'HST spectroscopic product (OBSTYPE=SPECTROSCOPIC).'

        # flat image, not a cube
        # isinstance NDData
        if self.input_has_extensions and not len(self.extension.choices):
            return 'No extensions available.'

        if isinstance(self.input, Spectrum):
            # Spectrum objects subclass NDData so they must be rejected explicitly
            supported_input_type = False

        elif isinstance(self.input, (fits.HDUList, fits.hdu.image.ImageHDU,
                                     NDData, np.ndarray, Data)):
            supported_input_type = True

        elif isinstance(self.input, (asdf.AsdfFile)) or \
                (HAS_ROMAN_DATAMODELS and isinstance(self.input, (rdd.DataModel, rdd.ImageModel))):
            supported_input_type = True

        else:
            supported_input_type = False

        if not supported_input_type:
            return 'Input is not a supported image data type.'

        # 3D numpy arrays are valid if they have extension choices set up
        if isinstance(self.input, np.ndarray) and self.input.ndim == 3:
            if len(self.extension.choices) > 0:
                return ''
            return 'No extensions available for 3D array.'

        output = self.output
        is_spectral = all([wcs_is_spectral(getattr(data, 'coords', None)) for data in output])
        if is_spectral:
            # Reject 2D spectra with spectral WCS coordinates
            # that pass the FITS/NDData condition
            return 'Input has spectral WCS coordinates.'
        return ''

    @observe('viewer_create_new_selected')
    def _on_create_new_viewer_selected(self, msg):
        """
        If the orientation plugin does not exist but the new selected viewer to
        create is an image viewer, expose the option to align by pixels or WCS
        because the creation of the app's first image viewer will cause the
        Orientation plugin relevancy to change.
        """

        align_plg = self._app._jdaviz_helper.plugins.get('Orientation', None)
        if align_plg is None:
            self.expose_align_by_options = (msg['new'] == 'Image')

    def _glue_data_wcs_to_fits(self, glue_data):
        """
        Re-set data.coords to a SIP approximation of the GWCS, if
        gwcs_to_fits_sip is True and data.coords is a GWCS. If these conditions
        are met but this approximation is not possible, a warning will be
        emitted and the original GWCS will be used.
        """
        if isinstance(glue_data.coords, GWCS):
            glue_data.coords = _try_gwcs_to_fits_sip(glue_data.coords)
        return glue_data

    def _get_label_with_extension(self, prefix, ext=None, ver=None):
        full_ext = ",".join([str(e) for e in (ext, ver) if e is not None])
        return f"{prefix}[{full_ext}]" if len(full_ext) else prefix

    @observe('extension_selected', 'data_label_as_prefix')
    def _set_default_data_label(self, *args):
        if not hasattr(self, 'data_label'):
            return

        if self.default_data_label_from_resolver:
            prefix = self.default_data_label_from_resolver
        else:
            prefix = "Image"

        is_prefix = False
        if self.input_has_extensions and hasattr(self, 'extension'):
            if self.extension.selected_name is None:
                return
            if len(self.extension.selected_name) == 1 and not self.data_label_as_prefix:
                # selected_obj may be an ndarray object if input is a roman data model
                ver = getattr(self.extension.selected_obj[0], 'ver', None)
                # only a single extension selected
                default_label = self._get_label_with_extension(
                    prefix,
                    ext=self.extension.selected_name[0],
                    ver=ver)
            else:
                # multiple extensions selected,
                # only show the prefix and append the extension later during import
                default_label = prefix
                is_prefix = True
        elif (self.data_label_as_prefix or
              (isinstance(self.input, NDData) and
               getattr(self.input, 'meta', {}).get('plugin', None) is None)):
            # will append with [DATA]/[UNCERTAINTY]/[MASK] later
            # TODO: allow user to select extensions and include in same logic as HDUList
            default_label = prefix
            is_prefix = True
        else:
            default_label = prefix

        self.data_label_is_prefix = is_prefix
        self.data_label_suffices = ([self._get_label_with_extension("",
                                                                    ext_item.get('name'),
                                                                    ver=ext_item.get('ver', None)
                                                                    )
                                     for ext_item in self.ext_items]
                                    if is_prefix else [])
        self.data_label.default = default_label

    @property
    def output(self):
        # NOTE: this should ALWAYS return a list of objects able to be imported into DataCollection
        # NDData or ndarray
        input = self.input

        # ImageHDU - treat as HDUList with single extension
        if isinstance(input, fits.hdu.image.ImageHDU):
            input = fits.HDUList([self.input])

        if isinstance(input, Data):
            # Already a Glue object
            data = [input,]
        elif isinstance(input, NDData):
            data = _nddata_to_glue_data(input)  # list of Data
        elif isinstance(input, np.ndarray):
            if input.ndim == 3 and len(getattr(self.extension, 'choices', [])) > 0:
                # 3D array with slices as extensions - use selected slices
                # selected_obj retrieves from manual_options which preserves the 'obj' key
                data = [_ndarray_to_glue_data(slice_arr)
                        for slice_arr in self.extension.selected_obj]
            elif input.ndim == 2:
                # 2D array
                data = [_ndarray_to_glue_data(input)]
            elif input.ndim == 3:
                n_slices = min(input.shape[0], MAX_N_SLICE)
                data = [_ndarray_to_glue_data(input[i, :, :]) for i in range(n_slices)]
            else:
                raise ValueError(f'Cannot load as image with ndim={input.ndim}')
        # asdf
        elif isinstance(input, asdf.AsdfFile):
            data = [_roman_asdf_2d_to_glue_data(input, ext=ext)
                    for ext in self.extension.selected_name]
        # roman data models
        elif HAS_ROMAN_DATAMODELS and isinstance(input, rdd.DataModel):
            data = [_roman_asdf_2d_to_glue_data(input, ext=ext)
                    for ext in self.extension.selected_name]
        # JWST ASDF-in-FITS
        elif isinstance(input, fits.HDUList) and 'ASDF' in input:
            data = [_jwst2data(hdu, input) for hdu in self.extension.selected_obj]
        # FITS
        else:
            data = [_hdu2data(hdu, input) for hdu in self.extension.selected_obj]

        ext_names = self.extension.selected_name if self.input_has_extensions and len(getattr(self.extension, 'choices', [])) > 0 else [None] * len(data)  # noqa
        for d, ext_name in zip(data, ext_names):
            if d is None:
                continue
            d.meta['_extname'] = ext_name
            for component_id in d.main_components:
                if component_id.label.lower().startswith("dq"):
                    # for DQ components, map zeros to nans
                    # so that they are not displayed in the DQ colormap
                    cid = d.get_component(component_id)
                    data_arr = np.float32(cid.data)
                    data_arr[data_arr == 0] = np.nan
                    d.update_components({cid: data_arr})

        return data

    @property
    def ext_items(self):
        if self.input_has_extensions:
            return self.extension.selected_item_list
        elif isinstance(self.input, NDData):
            return [{'name': name} for name in ('DATA', 'MASK', 'UNCERTAINTY')]  # noqa must match order in _nddata_to_glue_data
        else:
            # remaining inputs (a bare glue Data object or a 2D ndarray) always
            # produce a single output, so avoid computing self.output just for its length
            return [{}]

    def _data_label_for_ext(self, base_data_label, ext_item):
        """
        Determine the data label for some extension of the file.
        """
        if self.data_label_is_prefix:
            # If data_label is a prefix, we need to append the extension
            # to the data label.
            return self._get_label_with_extension(base_data_label,
                                                  ext_item.get('name'),
                                                  ver=ext_item.get('ver', None))

        # If data_label is not a prefix, we use it as is.
        return base_data_label

    @staticmethod
    def _find_sci_parent_ext(ext_item, candidate_ext_items):
        """
        Return the SCI/DATA extension (matching ver) that should act as the
        parent of ``ext_item``, or None if no suitable science parent exists.
        """
        for other_ext_item in candidate_ext_items:
            if other_ext_item is ext_item:
                # an extension can't be its own parent
                continue

            if (other_ext_item.get('name').lower() in ('sci', 'data')
                    and other_ext_item.get('ver', None) == ext_item.get('ver', None)):
                return other_ext_item

        return None

    def _determine_parent_label(self, parent_selected, ext_item, base_data_label,
                                selected_ext_items, all_ext_items, dc_hash_to_label):
        """
        Determine the parent data label to associate with the extension being
        imported based on the ``Parent Dataset`` selection.

        * ``'None'``: never associate, even with multiple extensions.
        * a specific dataset label: associate with that dataset.
        * ``'Auto'``: associate other extensions (e.g. ERR, DQ) with the
          matching science (SCI/DATA, matching ver) extension. The science parent
          may either be part of the current import or already present in the data
          collection (matched by data hash), so that extensions loaded later still
          associate with a previously-loaded science extension.
        """
        if parent_selected == 'None':
            return None
        elif parent_selected != 'Auto':
            return parent_selected

        parent_ext = self._find_sci_parent_ext(ext_item, all_ext_items)
        # Data coming from a plugin is never auto-associated
        if (getattr(self.input, 'meta', {}).get('plugin', None) is not None or
                parent_ext is None):
            return None

        # If the science parent is part of the current import, use its new label
        if any(parent_ext is sel_ext for sel_ext in selected_ext_items):
            return self._data_label_for_ext(base_data_label, parent_ext)

        # Otherwise associate with a matching science parent already in the
        # data collection (matched by data hash from the extension dropdown)
        parent_hash = parent_ext.get('data_hash')
        return dc_hash_to_label.get(parent_hash, None)

    def _parent_labels_for_selection(self, base_data_label, ext_items):
        """
        Return a list, aligned with ``ext_items``, of the parent data label that
        will be assigned to each extension on import (``None`` where the
        extension will be imported without any association).
        """
        # Grab all extensions available in the extension dropdown.
        # Used to find a parent even when said parent isn't part of the current selection.
        if self.input_has_extensions:
            all_ext_items = self.extension.items
        else:
            all_ext_items = ext_items

        # Map data hash -> label for data already in the data collection so that
        # 'Auto' can associate new children with a previously loaded parent.
        dc_hash_to_label = {data.meta.get('_data_hash'): data.label
                            for data in self._app.data_collection}

        parent_labels = []
        for ext_item in ext_items:
            data_label = self._data_label_for_ext(base_data_label, ext_item)
            parent_label = self._determine_parent_label(self.parent.selected, ext_item,
                                                        base_data_label, ext_items,
                                                        all_ext_items, dc_hash_to_label)
            # an extension can never be its own parent
            parent_labels.append(parent_label if parent_label != data_label else None)
        return parent_labels

    def _no_self_parenting(self, data):
        """
        Data being imported can't be its own parent. Matched on hash so this holds
        whether the entry is being overwritten or loaded alongside as a copy under a new label.
        """
        if not hasattr(self, 'extension'):
            # no extensions to match against (or still in __init__)
            return True
        hashes = [item.get('data_hash') for item in self.extension.selected_item_list]
        data_hash = data.meta.get('_data_hash')
        return data_hash is None or data_hash not in hashes

    @observe('extension_selected')
    def _update_parent_choices(self, *args):
        if hasattr(self, 'parent'):
            self.parent._update_items()

    @observe('parent_selected', 'extension_selected',
             'data_label_value', 'data_label_as_prefix')
    def _update_parenting_msg(self, *args):
        """
        Child data always follows its parent into that parent's viewer(s), so replace
        the viewer selection with a message when every entry is parented.
        """
        if not hasattr(self, 'parent') or not hasattr(self, 'data_label'):
            return
        if self.input_has_extensions and not hasattr(self, 'extension'):
            return

        ext_items = self.ext_items
        parents = self._parent_labels_for_selection(self.data_label_value, ext_items)
        labels = [self._data_label_for_ext(self.data_label_value, ext_item)
                  for ext_item in ext_items]
        # no need to advertise where a child will land when its parent is part of the
        # same import, since the viewer selection then applies to that parent anyways
        child_parent_pairs = [(label, parent) for label, parent in zip(labels, parents)
                              if parent is not None and parent not in labels]

        if not len(child_parent_pairs):
            self.parenting_msg = ''
            self.hide_viewer_select = False
            return

        children = [label for label, parent in child_parent_pairs]
        unique_parents = sorted(set(parent for label, parent in child_parent_pairs))
        viewers = [label for label, viewer in self._app._jdaviz_helper.viewers.items()
                   if len(set(unique_parents) & set(viewer.data_menu.data_labels_loaded))]
        target = f"the viewer(s) containing {', '.join(unique_parents)}"
        target = f"{target}: {', '.join(viewers)}." if len(viewers) else f"{target} (none)."

        self.parenting_msg = f"{', '.join(children)} will be loaded into {target}"
        self.hide_viewer_select = len(children) == len(parents)

    def __call__(self):

        base_data_label = self.data_label_value
        outputs = self.output
        ext_items = self.ext_items

        # Determine all parents up-front to ensure that UI messages correctly
        # reflect where child data will actually be loaded.
        # I.e. if we were to call _parent_labels_for_selection in loop, the resulting label
        # might conflict with the _parent_labels_for_selection call in _update_parenting_msg.
        parent_labels = self._parent_labels_for_selection(base_data_label, ext_items)

        for output, ext_item, parent_data_label in zip(outputs, ext_items, parent_labels):
            if output is None:
                # needed for NDData where one of the "extensions" might
                # not be present.  Remove this once users can select
                # which to import.
                continue

            # Determine data label
            data_label = self._data_label_for_ext(base_data_label, ext_item)

            if self.gwcs_to_fits_sip:
                output = self._glue_data_wcs_to_fits(output)

            self.add_to_data_collection(output, data_label, data_hash=ext_item.get('data_hash'),
                                        parent=parent_data_label,
                                        cls=CCDData)

        align_plg = self._app._jdaviz_helper.plugins.get('Orientation', None)
        if align_plg is not None:
            align_plg.align_by.selected = self.align_by.selected

    def assign_component_type(self, comp_id, comp, units, physical_type):
        return _spatial_assign_component_type(comp_id, comp, units, physical_type)


def _validate_fits_image2d(item):
    hdu = item.get('obj')
    return (hdu.data is not None and hdu.is_image and hdu.data.ndim == 2
            and not wcs_is_spectral(getattr(hdu, 'coords', None)))


def _validate_asdf_image_ext(item):
    asdf_file = item.get('obj')
    extension = item.get('name')

    # if ASDF has WCS, check for two world dimensions
    traverse_tree = asdf_file.tree
    nested_keys = ['roman', 'meta', 'wcs']
    for key in nested_keys:
        traverse_tree = traverse_tree.get(key, {})

    if traverse_tree == {} or extension == 'meta':
        return False

    return getattr(traverse_tree, 'world_n_dim') == 2


def _validate_roman_imagemodel_ext(item):
    datamodel = item.get('obj')
    extension = item.get('name')

    # if datamodel has WCS, check for two dimensions
    # in the data extension:
    nested_keys = ['properties', extension, 'ndim']
    traverse_schema = datamodel.get_schema()
    for key in nested_keys:
        traverse_schema = traverse_schema.get(key, {})
    return traverse_schema == 2


def _hdu2data(hdu, hdulist, include_wcs=True):
    if 'BUNIT' in hdu.header:
        bunit = _validate_bunit(hdu.header['BUNIT'], raise_error=False)
    else:
        bunit = ''

    comp_label = f'{hdu.name.upper()},{hdu.ver}'

    data = Data()
    if hdulist is not None and hdu.name != 'PRIMARY' and 'PRIMARY' in hdulist:
        data.meta[PRIHDR_KEY] = standardize_metadata(hdulist['PRIMARY'].header)
    data.meta.update(standardize_metadata(hdu.header))
    if include_wcs:
        data.coords = WCS(hdu.header, hdulist, preserve_units=True)
    component = Component.autotyped(hdu.data, units=bunit)
    with warnings.catch_warnings():
        warnings.simplefilter('ignore', category=AstropyWarning)
        data.add_component(component=component, label=comp_label)

    return data


def _validate_bunit(bunit, raise_error=False):
    # TODO: Handle weird FITS BUNIT values here, as needed.
    if bunit == 'ELECTRONS/S':
        valid = 'electron/s'
    elif bunit == 'ELECTRONS':
        valid = 'electron'
    else:
        try:
            u.Unit(bunit)
        except Exception:
            if raise_error:
                raise
            valid = ''
        else:
            valid = bunit
    return valid


def _ndarray_to_glue_data(arr):
    if arr.ndim != 2:
        raise ValueError(f'Cannot load as image with ndim={arr.ndim}')

    data = Data()
    component = Component.autotyped(arr)
    data.add_component(component=component, label='DATA')
    return data


def _nddata_to_glue_data(ndd):
    if ndd.data.ndim != 2:
        raise ValueError(f'Cannot load as image with ndim={ndd.data.ndim}')

    returned_data = []
    for attrib in ('data', 'mask', 'uncertainty'):
        arr = getattr(ndd, attrib)
        if arr is None:
            returned_data.append(None)
            continue
        comp_label = attrib.upper()
        cur_data = Data()
        cur_data.meta.update(standardize_metadata(ndd.meta))
        if ndd.wcs is not None:
            cur_data.coords = ndd.wcs
        raw_arr = arr
        if attrib == 'data':
            bunit = ndd.unit or ''
        elif attrib == 'uncertainty':
            raw_arr = arr.array
            bunit = arr.unit or ''
        else:
            bunit = ''
        component = Component.autotyped(raw_arr, units=bunit)
        cur_data.add_component(component=component, label=comp_label)
        returned_data.append(cur_data)
    return returned_data


def _roman_asdf_2d_to_glue_data(file_obj, ext=None, try_gwcs_to_fits_sip=False):
    meta = standardize_roman_metadata(file_obj)
    gwcs = meta.get('wcs', None)

    if try_gwcs_to_fits_sip and gwcs is not None:
        coords = _try_gwcs_to_fits_sip(gwcs)
    else:
        coords = gwcs

    comp_label = ext.upper()
    data = Data(coords=coords)

    if HAS_ROMAN_DATAMODELS and isinstance(file_obj, rdd.DataModel):
        ext_values = file_obj[ext]
        meta = file_obj.meta

    else:
        ext_values = file_obj.tree.get('roman', {}).get(ext)
        meta = file_obj.tree.get('roman', {}).get('meta', {})

    product_type = meta.get('product_type', '')
    model_type = meta.get('model_type', '')
    flux_calibration = meta.get('cal_step', {}).get('flux', '')

    nested_keys = ['roman', ext, 'unit']
    traverse_schema = file_obj.schema_info('unit')

    for key in nested_keys:
        traverse_schema = traverse_schema.get(key, {})

    # uncal and coadds will have one unique unit at this step,
    # cal files will have two possible units in a list:
    unit_info = getattr(traverse_schema, 'info', '')

    # if cal file, identify which of the two units to adopt:
    if isinstance(unit_info, list) and (model_type == 'ImageModel' or product_type == 'l2'):
        if flux_calibration == 'INCOMPLETE':
            unit_info = unit_info[0]  # DN / s
        elif flux_calibration == 'COMPLETE':
            unit_info = unit_info[1]  # MJy / sr
        else:
            unit_info = ''

    # if there's no unit identified by `schema_info` at this point, fall back
    # on the metadata to identify the expected units
    if unit_info == '':
        if model_type == 'ScienceRawModel' or product_type == 'UNCAL':
            unit_info = 'DN'
        elif model_type == 'ImageModel' or product_type == 'l2':
            if flux_calibration == 'INCOMPLETE':
                unit_info = 'DN / s'
            elif flux_calibration == 'COMPLETE':
                unit_info = 'MJy / sr'
            else:
                unit_info = ''
        elif model_type == 'MosaicModel' or product_type == 'p_visit_coadd':
            unit_info = 'MJy / sr'

    units = u.Unit(unit_info)
    component = Component(np.asarray(ext_values), units=units)
    data.add_component(component=component, label=comp_label)
    data.meta.update(standardize_metadata(dict(meta)))
    return data


def _jwst2data(hdu, hdulist, try_gwcs_to_fits_sip=False):
    comp_label = hdu.name.lower()
    if comp_label.startswith("sci"):
        comp_label = 'data'
    data = Data()
    unit_attr = f'bunit_{comp_label}'

    try:
        # This is very specific to JWST pipeline image output.
        with asdf_in_fits.open(hdulist) as af:
            dm = af.tree
            dm_meta = af.tree["meta"]
            data.meta.update(standardize_metadata(dm_meta))

            if unit_attr in dm_meta:
                bunit = _validate_bunit(dm_meta[unit_attr], raise_error=False)
            else:
                bunit = ''

            # This is instance of gwcs.WCS, not astropy.wcs.WCS
            if dm_meta.get('wcs', None) is not None:
                gwcs = dm_meta['wcs']

                if try_gwcs_to_fits_sip:
                    data.coords = _try_gwcs_to_fits_sip(gwcs)
                else:
                    data.coords = gwcs
            # keys in the asdf tree are lower case
            imdata = dm[comp_label]
            component = Component.autotyped(imdata, units=bunit)

            # Might have bad GWCS. If so, we exclude it.
            try:
                data.add_component(component=component, label=comp_label)

            except Exception:  # pragma: no cover
                data.coords = None
                data.add_component(component=component, label=comp_label)

    # TODO: Do not need this when jwst.datamodels finally its own package.
    # This might happen for grism image; fall back to FITS loader without WCS.
    except Exception:
        if comp_label == 'data':
            new_ext = 'sci'
        else:
            new_ext = hdu.name
        new_hdu = hdulist[new_ext]
        return _hdu2data(new_hdu, hdulist, include_wcs=False)

    return data
