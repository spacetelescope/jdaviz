import operator
import os
import time
import threading
import warnings
from collections import deque
from comm import DummyComm
from contextlib import contextmanager
from inspect import signature
import ipywidgets.widgets.widget as _widget_mod
from urllib.parse import urlparse
import fnmatch
import re
import hashlib
import multiprocessing as mp
from joblib import Parallel, delayed

from astropy.coordinates.name_resolve import NameResolveError
import errno
from http.client import responses
from requests import exceptions as request_errors
import socket
import ssl
from urllib3 import exceptions as urllib3_errors

import asdf
import fsspec
import numpy as np
from astropy.io import fits
from astropy.utils import minversion
from astropy.utils.data import download_file
from astropy.wcs import WCS
from astropy.wcs.wcsapi import BaseHighLevelWCS
from astropy.table import Table
import astropy.units as u
from astroquery.exceptions import TimeoutError as AstroqueryTimeoutError
from astroquery.mast import Observations, conf
from gwcs import WCS as gwcs
from gwcs.coordinate_frames import CompositeFrame, SpectralFrame
from matplotlib import colors as mpl_colors
import matplotlib.cm as cm
import photutils
from photutils.utils import make_random_cmap
from regions import CirclePixelRegion, CircleAnnulusPixelRegion
from specutils.utils.wcs_utils import SpectralGWCS
from spherical_geometry.polygon import SphericalPolygon
import stdatamodels

from glue.config import settings
from glue.config import colormaps as glue_colormaps
from glue.core import BaseData
from glue.core.exceptions import IncompatibleAttribute
from glue.core.subset import SubsetState, RangeSubsetState, RoiSubsetState
from glue_astronomy.spectral_coordinates import SpectralCoordinates
from ipyvue import watch


__all__ = ['SnackbarQueue', 'enable_hot_reloading', 'bqplot_clear_figure',
           'standardize_metadata', 'ColorCycler', 'alpha_index', 'alpha_index_to_int',
           'get_subset_type', 'cached_uri', 'download_uri_to_path', 'layer_is_2d',
           'layer_is_2d_spectrum', 'layer_is_2d_or_3d', 'layer_is_image_data', 'layer_is_wcs_only',
           'get_wcs_only_layer_labels', 'get_top_layer_index',
           'get_reference_image_data', 'standardize_roman_metadata',
           'wildcard_match', 'cmap_samples', 'glue_colormaps',
           'att_to_componentid', 'create_data_hash',
           'in_ra_comps', 'in_dec_comps', 'SPECTRAL_AXIS_COMP_LABELS',
           'hst_obstype', 'suppress_widget_comms']

NUMPY_LT_2_0 = not minversion("numpy", "2.0.dev")
STDATAMODELS_LT_402 = not minversion(stdatamodels, "4.0.2.dev")
PHOTUTILS_GE_3 = minversion(photutils, '2.3.1.dev')

# For Metadata Viewer plugin internal use only.
PRIHDR_KEY = '_primary_header'
COMMENTCARD_KEY = '_fits_comment_card'

JDAVIZ_CONFIGS = ('mosviz', 'specviz', 'specviz2d', 'imviz', 'cubeviz', 'rampviz')
SPECTRAL_AXIS_COMP_LABELS = ('Wavelength', 'Wave', 'Frequency', 'Energy',
                             'Velocity', 'Wavenumber',
                             'World 0', 'World 1',
                             'Pixel Axis 0 [x]', 'Pixel Axis 1 [x]')

# regular expressions to guess which columns correspond to ra, dec, x, y
COORD_PATTERNS = {
    "ra": re.compile(r'^ra$|^ra|ra$|^rightascension$|^rightascension|rightascension$|^right$|^ascension$', re.IGNORECASE), # noqa
    "dec": re.compile(r'^dec$|^dec|dec$|^declination$|^declination|declination$', re.IGNORECASE), # noqa
    "x": re.compile(r'^x(pix(el)?)$|^x$|^x', re.IGNORECASE),
    "y": re.compile(r'^y(pix(el)?)$|^y$|^y', re.IGNORECASE),
}

COORD_WORDS_TO_EXCLUDE = ['radius', 'radio', 'radial', 'extragalactic',
                          'infrared', 'fraction', 'gradient', 'ratio',
                          'integrated,' 'radian', 'random', 'parallax', 'range',
                          'decade', 'decadal', 'decrement', 'deconvolve',
                          'err', 'bbox', 'min', 'max', 'error', 'xp', 'ramp',
                          'rate', 'rays']


@contextmanager
def suppress_widget_comms():
    """Prevent widgets created within this block from opening frontend comms.

    Every ipywidgets/ipyvuetify widget opens a comm (a message channel to the
    browser) as soon as it's constructed, which emits messages on Jupyter's IOPub channel.
    Some of the code constructs temporary widgets, most notably during the loader process, e.g.
    finding valid resolvers which builds (and throws away) a
    resolver widget for every resolver on every ``load()`` call. When
    many datasets are loaded in a loop, the resulting flood of comm messages can
    exceed Jupyter's IOPub message-rate limit ("IOPub message rate exceeded").

    Here, the ``create_comm`` method temporarily uses a dummy comm to prevent temporary widgets
    from sending messages to the browser. Widgets constructed in this block are still fully
    functional Python objects.

    Notes
    -----
    This swaps a module-level attribute, so it should only be used on short, synchronous
    blocks that don't display their widgets (such as resolver matching).
    """

    original_create_comm = _widget_mod.comm.create_comm
    _widget_mod.comm.create_comm = lambda *args, **kwargs: DummyComm(*args, **kwargs)
    try:
        yield
    finally:
        _widget_mod.comm.create_comm = original_create_comm


def in_ra_comps(comp):
    ra_pattern = re.compile(r'^ra$|^ra|ra$|^right$|^ascension$', re.IGNORECASE)
    tokens = re.split(r'[\s_\-\.]+', comp)
    return (not any(token in COORD_WORDS_TO_EXCLUDE for token in tokens)
            and any(ra_pattern.search(t) for t in tokens)
            )


def in_dec_comps(comp):
    dec_pattern = re.compile(r'^dec$|^dec|dec$|^declination$', re.IGNORECASE)
    tokens = re.split(r'[\s_\-\.]+', comp)
    return (not any(token in COORD_WORDS_TO_EXCLUDE for token in tokens)
            and any(dec_pattern.search(t) for t in tokens)
            )


class SnackbarQueue:
    """
    Class that performs the role of VSnackbarQueue, which is not
    implemented in ipyvuetify.
    """

    def __init__(self):
        self.queue = deque()
        # suppress popups but potentially still log to history
        self.suppress_popups = False
        # track whether we're showing a loading message which won't clear by timeout,
        # but instead requires another message with msg.loading = False to clear
        self.loading = False
        # track whether this is the first message - we'll increase the timeout for that
        # to give time for the app to load.
        self.first = True

    def put(self, state, logger_plg, msg, history=True, popup=True, timestamp=None):
        if msg.color not in ['debug', 'info', 'warning', 'error', 'success', None]:
            raise ValueError(f"color ({msg.color}) must be on of: debug, info, warning, error, success")  # noqa

        if timestamp is None:
            timestamp = time.time()

        if self.suppress_popups:
            popup = False

        if not msg.loading and history and logger_plg is not None:
            self._add_to_history(logger_plg, msg, timestamp)

        if not (popup or msg.loading):
            if self.loading:
                # then we still need to clear the existing loading message
                self.loading = False
                self.close_current_message(state)
            return

        if msg.loading:
            # immediately show the loading message indefinitely until cleared by a new message
            # with loading=False (or overwritten by a new indefinite message with loading=True)
            self.loading = True
            self._write_message(state, msg)
        elif self.loading:
            # clear the loading state, immediately show this message, then re-enter the queue
            self.loading = False
            self._write_message(state, msg)
        else:
            warn_and_err = ('warning', 'error')
            if msg.color in warn_and_err:
                if (state.snackbar.get('show') and
                        ((msg.color == 'warning' and state.snackbar.get('color') in warn_and_err) or  # noqa
                         (msg.color == 'error' and state.snackbar.get('color') == 'error'))):
                    # put this NEXT in the queue immediately FOLLOWING all warning/errors
                    non_warning_error = [msg.color not in warn_and_err for msg in self.queue]  # noqa
                    if True in non_warning_error:
                        # insert BEFORE index
                        self.queue.insert(non_warning_error.index(True), msg)
                    else:
                        self.queue.append(msg)
                else:
                    # interrupt the queue IMMEDIATELY
                    # (any currently shown messages will repeat after)
                    self._write_message(state, msg)
            else:
                # put this LAST in the queue
                self.queue.append(msg)
            if len(self.queue) == 1:
                self._write_message(state, msg)

    @staticmethod
    def _add_to_history(logger_plg, msg, timestamp):
        t = time.localtime(timestamp)
        new_history = {'time': f'{t.tm_hour}:{t.tm_min:02d}:{t.tm_sec:02d}',
                       'timestamp': timestamp, 'text': msg.text,
                       'color': msg.color, 'traceback': msg.traceback}
        # for now, we'll hardcode the max length of the stored history
        if len(logger_plg.history) >= 50:
            logger_plg.history = logger_plg.history[1:] + [new_history]
        else:
            logger_plg.history = logger_plg.history + [new_history]

    def close_current_message(self, state):

        if self.loading:
            # then we've been interrupted, so keep this item in the queue to show after
            # loading is complete
            return

        # turn off snackbar itself
        state.snackbar['show'] = False

        if len(self.queue) > 0:
            # determine if the closed entry came from the queue (not an interrupt)
            # in which case we should remove it from the queue.  We clear here instead
            # of when creating the snackbar so that items that are interrupted
            # (ie by a loading message) will reappear again at the top of the queue
            # so they are not missed
            msg = self.queue[0]
            if msg.text == state.snackbar['text']:
                try:
                    _ = self.queue.popleft()
                except IndexError:
                    # in case the queue has been cleared in the meantime
                    pass

        # in case there are messages in the queue still,
        # display the next.
        if len(self.queue) > 0:
            msg = self.queue[0]
            self._write_message(state, msg)

    def _write_message(self, state, msg):
        state.snackbar['show'] = False
        state.snackbar['text'] = msg.text
        state.snackbar['color'] = msg.color
        # TODO: in vuetify >2.3, timeout should be set to -1 to keep open
        #  indefinitely
        state.snackbar['timeout'] = 0  # timeout controlled by thread
        state.snackbar['loading'] = msg.loading
        state.snackbar['show'] = True

        if msg.loading:
            # do not create timeout - the message will be indefinite until
            # cleared by another message
            return

        # timeout of the first message needs to be increased by a
        # few seconds to account for the time spent in page rendering.
        # A more elegant way to address this should be via a callback
        # from a vue hook such as  mounted(). It doesn't work though.
        # Since this entire queue effort is temporary anyway (pending
        # the implementation of VSnackbarQueue in ipyvuetify, it's
        # better to keep the solution contained all in one place here.
        timeout = msg.timeout
        if timeout < 500:
            # half-second minimum timeout
            timeout = 500
        if self.first:
            timeout += 5000
            self.first = False

        # create the timeout function which will close this message and
        # show the next message if one has been added to the queue since
        def sleep_function(timeout, text):
            timeout_ = float(timeout) / 1000
            time.sleep(timeout_)
            if state.snackbar['show'] and state.snackbar['text'] == text:
                # don't close the next message if the user manually clicked close!
                self.close_current_message(state)

        x = threading.Thread(target=sleep_function,
                             args=(timeout, msg.text),
                             daemon=True)
        x.start()


def enable_hot_reloading():
    """Use ``watchdog`` to perform hot reloading."""
    try:
        watch(os.path.dirname(__file__))
    except ModuleNotFoundError:
        print((
            'Watchdog module, needed for hot reloading, not found.'
            ' Please install with `pip install watchdog`'))


def bqplot_clear_figure(fig):
    """Clears a given ``bqplot.Figure`` to mimic matplotlib ``clf()``.
    This is necessary when we draw multiple plots across different plugins.
    """
    # Clear bqplot figure (copied from bqplot/pyplot.py)
    fig.marks = []
    fig.axes = []
    setattr(fig, 'axis_registry', {})


def alpha_index(index):
    """Converts an index to label (A-Z, AA-ZZ).

    Parameters
    ----------
    index : int
        Index between 0 and 701, inclusive. Higher number is accepted but
        will have special characters.

    Returns
    -------
    label : str
        String in the range A-Z, AA-ZZ if index is within 0-701 range, inclusive.

    Raises
    ------
    TypeError
        Index is not integer.

    ValueError
        Index is negative.
    """
    # if we ever want to support more than 702 layers, then we'll need a third
    # "digit" and will need to account for the horizontal space in the legends
    if not isinstance(index, int):
        raise TypeError("index must be an integer")
    if index < 0:
        raise ValueError("index must be positive")
    if index <= 25:
        # a-z
        return chr(97 + index)
    else:
        # aa-zz (26-701), then overflow strings like '{a'
        return chr(97 + index//26 - 1) + chr(97 + index % 26)


def alpha_index_to_int(label):
    """Inverse of `alpha_index`.

    Parameters
    ----------
    label : str
        A label previously generated by `alpha_index`.

    Returns
    -------
    index : int or None
        The index corresponding to ``label``, or `None` if ``label`` is not a
        valid `alpha_index` output (e.g. an ``mdi-`` icon or a sublayer label).
    """
    if not isinstance(label, str) or not label.isascii() or not label.islower():
        return None
    if len(label) == 1 and 'a' <= label <= 'z':
        return ord(label) - 97
    if len(label) == 2 and all('a' <= char <= 'z' for char in label):
        return (ord(label[0]) - 97 + 1) * 26 + (ord(label[1]) - 97)
    return None


def _try_gwcs_to_fits_sip(gw):
    """
    Try to convert this GWCS to FITS SIP. Some GWCS models
    cannot be converted to FITS SIP. In that case, a warning
    is raised and the GWCS is used, as is.
    """
    if isinstance(gw, gwcs):
        try:
            result = WCS(gw.to_fits_sip(), relax=True)

        except ValueError as err:
            warnings.warn(
                "The GWCS coordinates could not be simplified to "
                "a SIP-based FITS WCS, the following error was "
                f"raised: {err}",
                UserWarning
            )
            result = gw
    else:
        result = gw

    return result


def data_has_valid_wcs(data, ndim=None):
    """Check if given glue Data has WCS that is compatible with APE 14."""
    status = hasattr(data, 'coords') and isinstance(data.coords, BaseHighLevelWCS)
    if ndim is not None:
        status = status and data.coords.world_n_dim == ndim
    return status


def get_spatial_wcs(coords):
    """Return the 2D spatial (celestial) WCS of ``coords``.

    Parameters
    ----------
    coords : WCS-like or `None`
        WCS compatible with APE 14.

    Returns
    -------
    wcs : WCS-like or `None`
        The 2D spatial WCS, depending on the input:

        * 2D WCS (any type): returned as-is, with no conversion.
        * 3D FITS `~astropy.wcs.WCS` with celestial axes (e.g., a spectral cube):
          the celestial sub-WCS, ``coords.celestial``.
        * 3D GWCS with spatial (``pos.*``) world axes: a FITS SIP approximation
          of the celestial part, from ``to_fits_sip``. The fit is cached on the
          GWCS object, so it only runs once per WCS.

        `None` if ``coords`` is `None`, has no ``pixel_to_world``, has no
        spatial axes, or the GWCS approximation cannot be computed.
    """
    # no usable WCS
    if coords is None or not hasattr(coords, 'pixel_to_world'):
        return None

    # already 2D: treat as spatial and return unchanged (a 2D GWCS stays a GWCS)
    if getattr(coords, 'pixel_n_dim', None) == 2:
        return coords

    # 3D FITS WCS (e.g., spectral cube): drop the spectral axis
    if isinstance(coords, WCS) and coords.naxis == 3 and coords.has_celestial:
        return coords.celestial

    # 3D GWCS with spatial axes: GWCS can't be sliced like a FITS WCS,
    # so fit a FITS SIP approximation of its celestial part

    # if we already have a computed wcs, return this
    spatial_wcs = getattr(coords, '_jdaviz_celestial_wcs', None)
    if spatial_wcs is not None:
        return spatial_wcs

    if (isinstance(coords, gwcs) and type(coords) is not SpectralGWCS and
            getattr(coords, 'pixel_n_dim', None) == 3 and
            any((t or '').startswith('pos.') for t in coords.world_axis_physical_types)):

        bounding_box = None
        if coords.bounding_box is None:
            # to_fits_sip requires a bounding box; derive one from the pixel shape
            # (set on the WCS-only orientation layers of cubes) if available
            if coords.pixel_shape is None:
                return None
            bounding_box = tuple((-0.5, n - 0.5) for n in coords.pixel_shape)
        spatial_wcs = WCS(coords.to_fits_sip(bounding_box=bounding_box))

        # cache result, the fit is expensive and this is called frequently on mouseover
        coords._jdaviz_celestial_wcs = spatial_wcs

        return spatial_wcs

    # 1D/spectral-only WCS, 3D WCS without celestial axes, or unsupported type
    return None


def layer_is_table_data(layer):
    return isinstance(layer, BaseData) and layer.ndim == 1


_wcs_only_label = "_WCS_ONLY"


def is_wcs_only(layer):
    # identify WCS-only layers
    if hasattr(layer, 'layer'):
        layer = layer.layer

    return (
        # WCS-only layers have a metadata label:
        getattr(layer, 'meta', {}).get(_wcs_only_label, False)
    )


def is_not_wcs_only(layer):
    return not is_wcs_only(layer)


def layer_is_dq(lyr):
    data = getattr(lyr, 'data', None)
    metadata = getattr(data, 'meta', {})
    extension = metadata.get('_extname', '')
    if extension is None:
        return False
    return extension.upper() == 'DQ'


def layer_is_not_dq(lyr):
    return not layer_is_dq(lyr)


def standardize_metadata(metadata):
    """Standardize given metadata so it can be viewed in
    Metadata Viewer plugin. The input can be plain
    dictionary or FITS header object. Output is just a plain
    dictionary.
    """
    if isinstance(metadata, fits.Header):
        try:
            out_meta = dict(metadata)
            out_meta[COMMENTCARD_KEY] = metadata.comments
        except Exception:  # Invalid FITS header  # pragma: no cover
            out_meta = {}
    elif isinstance(metadata, dict):
        out_meta = metadata.copy()
        # specutils nests it but we do not want nesting
        if 'header' in metadata and isinstance(metadata['header'], fits.Header):
            out_meta.update(standardize_metadata(metadata['header']))
            del out_meta['header']
    else:
        raise TypeError('metadata must be dictionary or FITS header')

    return out_meta


def standardize_roman_metadata(data_model):
    """
    Metadata standardization for Roman datamodels ``meta`` attributes.

    Converts to a flat dictionary and strips the redundant top-level
    tags ("roman", and "meta").

    Parameters
    ----------
    data_model : `~roman_datamodels.datamodels.DataModel`
        Roman datamodel.

    Returns
    -------
    d : dict
        Flattened dictionary of metadata
    """
    # if the file is a Roman DataModel:
    if hasattr(data_model, 'to_flat_dict'):
        # Roman metadata are in nested dicts that we flatten:
        flat_dict_meta = data_model.to_flat_dict()

        # split off the redundant parts of the metadata:
        return {
            k.split('roman.meta.')[1]: v
            for k, v in flat_dict_meta.items()
            if 'roman.meta' in k
        }
    elif isinstance(data_model, asdf.AsdfFile):
        # otherwise use default standardization
        return standardize_metadata(data_model['roman']['meta'])


class ColorCycler:
    """
    Cycles through matplotlib's default color palette after first
    using the Glue default data color.
    """
    # default color cycle starts with the Glue default data color
    # followed by the matplotlib default color cycle, except for the
    # second color (orange) in the matplotlib cycle, which is too close
    # to the jdaviz accent color (also orange).
    default_dark_gray = settings._defaults['DATA_COLOR']
    default_color_palette = [
        default_dark_gray,
        '#1f77b4',
        '#2ca02c',
        '#d62728',
        '#9467bd',
        '#8c564b',
        '#e377c2',
        '#7f7f7f',
        '#bcbd22',
        '#17becf'
    ]

    def __init__(self, counter=-1):
        self.counter = counter

    def __call__(self):
        self.counter += 1

        cycle_index = self.counter % len(self.default_color_palette)
        color = self.default_color_palette[cycle_index]

        return color

    def reset(self):
        self.counter = -1


def _chain_regions(regions, ops):
    """
    Combine multiple regions into a compound pixel/sky region based on the
    specified operators.

    If the operators are valid binary operators recognized  by both glue and
    Regions, the function returns a compound region. Otherwise, it returns a
    list of individual regions paired with their respective operators, or just
    returns the region if regions only contains one region.

    Parameters
    ----------
    regions : list
        A list of region objects.
    ops : list of str
        A list of glue states that map to operator names to describe how to
        combine regions (e.g. 'AndState').

    Returns
    -------
    Compound region or list
        A single compound region if valid operators are provided; otherwise,
        a list of tuples containing individual regions and their associated
        operators.
    """

    if len(regions) == 1:
        return regions[0]

    valid_operators = {
        'AndState': operator.and_,
        'OrState': operator.or_,
        'XorState': operator.xor
    }

    operators = ops[1:]  # first subset doesn't need an operator

    # if regions cant be combined into a compound region as an annulus or with
    # and/or/xor, return list of tuples of (region, operator)
    annulus = _combine_if_annulus(regions[0], regions[1], operators[0])
    if annulus is None:
        if not np.all(np.isin(operators, list(valid_operators.keys()))):
            return list(zip(regions, [''] + operators))

    r1 = annulus or regions[0]
    for i in range(2 if annulus else 0, len(operators)):
        r1 = valid_operators[operators[i]](r1, regions[i + 1])

    return r1


def _combine_if_annulus(region1, region2, op):
    """
    Determine whether applying `region2` to `region1` using the specified
    operator results in a circular annulus. If the conditions are met,
    return a `CircleAnnulusPixelRegion`; otherwise, return `None`.
    """
    if (
        isinstance(region1, (CirclePixelRegion))
        and isinstance(region1, (CirclePixelRegion))
        and op == 'AndNotState'
        and region1.center == region2.center
        and region1.radius > region2.radius
    ):
        return CircleAnnulusPixelRegion(center=region1.center,
                                        inner_radius=region2.radius,
                                        outer_radius=region1.radius)


def _is_image_spatial_subset(subset):
    """Whether a spatial subset is defined entirely on 2D data, including WCS-only data."""
    return (get_subset_type(subset) == 'spatial'
            and all(att.parent.ndim == 2 for att in subset.subset_state.attributes))


def get_subset_type(subset):
    """
    Determine the subset type of a subset or layer

    Parameters
    ----------
    subset : glue.core.subset.Subset or glue.core.subset_group.GroupedSubset
        should have ``subset_state`` as an attribute, otherwise will return ``None``.

    Returns
    -------
    subset_type : str or None
        'spatial', 'spectral', 'temporal', or None
    """
    if not hasattr(subset, 'subset_state'):
        return None

    while hasattr(subset.subset_state, 'state1'):
        # this assumes no mixing between spatial and spectral subsets and just
        # taking the first component (down the hierarchical tree) to determine the type
        subset = subset.subset_state.state1

    if isinstance(subset.subset_state, RoiSubsetState):
        return 'spatial'
    elif isinstance(subset.subset_state, RangeSubsetState):
        # look within a SubsetGroup, or a single Subset
        subset_list = getattr(subset, 'subsets', [subset])

        for ss in subset_list:
            if hasattr(ss, 'data'):
                ss_data = ss.data
            elif hasattr(ss.att, 'parent'):
                # if `ss` is a subset state, it won't have a `data` attr,
                # check the world coordinate's parent data:
                ss_data = ss.att.parent
            else:
                # if we reach this `else`, continue searching
                # through other subsets in the group to identify the
                # subset type:
                continue

            # check for spectral coordinate in GWCS by looking for SpectralFrame
            if isinstance(ss_data.coords, gwcs):
                if isinstance(ss_data.coords, (SpectralFrame, SpectralGWCS)):
                    return 'spectral'
                elif isinstance(ss_data.coords, CompositeFrame):
                    if np.any([isinstance(frame, SpectralFrame) for frame in
                               ss_data.coords.output_frame.frames]):
                        return 'spectral'
                else:
                    continue

            # check for a spectral coordinate in FITS WCS:
            wcs_coords = (
                ss_data.coords.wcs.ctype if hasattr(ss_data.coords, 'wcs')
                else []
            )

            has_spectral_coords = (
                any(str(coord).startswith('WAVE') for coord in wcs_coords) or

                # also check for a spectral coordinate from the glue_astronomy translator:
                isinstance(ss_data.coords, (SpectralCoordinates, SpectralGWCS))
            )

            if has_spectral_coords:
                return 'spectral'

        # otherwise, assume temporal:
        return 'temporal'
    else:
        return None


class MultiMaskSubsetState(SubsetState):
    """
    A subset state that can include a different mask for different datasets.
    Adopted from https://github.com/glue-viz/glue/pull/2415

    Parameters
    ----------
    masks : dict
        A dictionary mapping data UUIDs to boolean arrays with the same
        dimensions as the data arrays.
    """

    def __init__(self, masks=None):
        super(MultiMaskSubsetState, self).__init__()
        self._masks = masks

    def to_mask(self, data, view=None):
        if data.uuid in self._masks:
            mask = self._masks[data.uuid]
            if view is not None:
                mask = mask[view]
            return mask
        else:
            raise IncompatibleAttribute()

    def copy(self):
        return MultiMaskSubsetState(masks=self._masks)

    def __gluestate__(self, context):
        serialized = {key: context.do(value) for key, value in self._masks.items()}
        return {'masks': serialized}

    def total_masked_first_data(self):
        first_data = next(iter(self._masks))
        return len(np.where(self._masks[first_data])[0])

    @classmethod
    def __setgluestate__(cls, rec, context):
        masks = {key: context.object(value) for key, value in rec['masks'].items()}
        return cls(masks=masks)


def unit_safe_table_read(*args, table_class=Table, **kwargs):
    """
    Read Astropy Table while handling unrecognized FITS unit strings.
    """
    # Astropy's FITS unit parser does not support the syntax '(MJy/sr)^2'.
    # We suppress this specific warning because the unrecognized units
    # are reparsed below using Astropy's generic unit parser, after
    # enabling '(MJy/sr)^2' as a custom unit.
    # Note: '(MJy/sr)^2' is the syntax for variance in JWST data products
    # as of Dec 2026. Astropy's unit parser is hard coded as 'fits' format.
    # Fits does accept 'MJy2 sr-2' instead.

    with warnings.catch_warnings():
        warnings.filterwarnings(
            "ignore",
            message=r"'\(MJy/sr\)\^2' did not parse as fits unit",
            category=u.UnitsWarning
        )
        table = table_class.read(*args, **kwargs)

    for col in table.itercols():
        col_unit = getattr(col, 'unit', None)
        if isinstance(col_unit, u.UnrecognizedUnit):
            try:
                col.unit = u.Unit(str(col_unit), parse_strict='raise')
            except ValueError:
                pass

    return table


def get_cloud_fits(possible_uri, ext=None, fsspec_filesystem=None):
    """
    Load one or more extensions from a remote FITS file by its S3 URI.

    If ``possible_uri`` is an S3 URI, the specified extensions from the FITS
    file will be opened remotely using `astropy.io.fits` with `fsspec`.
    Anonymous access is assumed for S3 unless ``fsspec_filesystem`` is provided.

    Parameters
    ----------
    possible_uri : str
        A path or URI to the FITS file. If the URI uses the ``s3://`` scheme,
        the file is accessed via fsspec and returned as an `~astropy.io.fits.HDUList`.
    ext : int, str, or list, optional
        Extension(s) to load from the FITS file. Can be an integer index (e.g., 0),
        a string name (e.g., "SCI"), or a list of such values. If `None`, all extensions
        are loaded.
    fsspec_filesystem : `fsspec.spec.AbstractFileSystem` or None, optional
        If credentialed access is required for an S3 resource, pass in
        an instance of ``fsspec.filesystem('s3', ...)`` or `s3fs.core.S3FileSystem`
        initialized with an AWS ``profile``, or ``key`` and ``secret``. See the
        `s3fs documentation <https://s3fs.readthedocs.io/en/latest/#credentials>`_
        for more details.

    Returns
    -------
    file_obj : `~astropy.io.fits.HDUList` or str
        If the URI is an S3 FITS file, returns an `HDUList` containing the requested
        extensions. Otherwise, returns the original input string.
    """
    downloaded_hdus = []
    # load the requested extensions into local memory:
    if fsspec_filesystem is None:
        fsspec_filesystem = fsspec.filesystem("s3", anon=True)

    # this double-context can be reduced to one after this PR
    # is merged: https://github.com/astropy/astropy/pull/19294
    with fsspec_filesystem.open(possible_uri) as file_stream:
        with fits.open(file_stream) as hdul:
            if ext is None:
                ext_list = list(range(len(hdul)))
            elif not isinstance(ext, list):
                ext_list = ['PRIMARY', ext]
            else:
                ext_list = ['PRIMARY'] + ext

            for extension in ext_list:
                hdu_obj = hdul[extension]
                downloaded_hdus.append(hdu_obj.copy())

            file_obj = fits.HDUList(downloaded_hdus)
            return file_obj


def get_cloud_asdf(possible_uri, fsspec_filesystem=None):
    """
    Open an ASDF file stream from an S3 URI using fsspec. Return the input
    unchanged if it is not an S3 URI.

    If an open filestream is returned, the file data will not be transferred
    from S3 to local memory until a specific attribute on the data model
    is called which returns a numpy array, like ``data_model.data``.

    Anonymous access is assumed by default, and credentials are supported by
    providing an `fsspec_filesystem` instance.

    Parameters
    ----------
    possible_uri : str
        A path or URI to the ASDF file. If the URI uses the ``s3://`` scheme,
        the file is accessed via fsspec and returned as a
        `roman_datamodels.datamodels.DataModel`.
    fsspec_filesystem : `fsspec.spec.AbstractFileSystem` or None, optional
        If credentialed access is required for an S3 resource, pass in
        an instance of ``fsspec.filesystem('s3', ...)`` or `s3fs.core.S3FileSystem`
        initialized with an AWS ``profile``, or ``key`` and ``secret``. See the
        `s3fs documentation <https://s3fs.readthedocs.io/en/latest/#credentials>`_
        for more details.

    Returns
    -------
    file_obj : `~roman_datamodels.datamodels.DataModel` or str
        If the URI is an S3 FITS file, returns an `HDUList` containing the requested
        extensions. Otherwise, returns the original input string.
    """
    import roman_datamodels.datamodels as rdd

    if fsspec_filesystem is None:
        # by default, use anonymous access
        fsspec_filesystem = fsspec.filesystem(protocol='s3', anon=True)

    file_stream = fsspec_filesystem.open(possible_uri)
    data_model = rdd.open(file_stream)
    return data_model


def cached_uri(uri):
    # return a filename if it exists in the working directory, otherwise return the URI
    # this is used in CI tests where the MAST files are downloaded by a separate workflow,
    # cached, and restored in the tox working directory to avoid downloading them again
    fname = uri.split(':')[-1].split('/')[-1]
    if os.path.isfile(fname):
        return fname
    return uri


def download_uri_to_path(possible_uri, cache=None, local_path=os.curdir, timeout=None,
                         fsspec_filesystem=None, dryrun=False):
    """
    Download a local copy of remote data from a URI (or a URL). Return the input if it
    cannot be parsed as a URI.

    If ``possible_uri`` is a MAST URI, the file will be retrieved via
    astroquery's `~astroquery.mast.ObservationsClass.download_file`.
    If ``possible_uri`` is a URL, it will be retrieved via astropy with
    `~astropy.utils.data.download_file`.

    Parameters
    ----------
    possible_uri : str or other
        This input will be returned without changes if it is not a string,
        or if it is a local file path to an existing file. Otherwise,
        it will be parsed as a URI. Local file URIs beginning with ``file://``
        are not supported by this method – nor are they necessary, since string
        paths without the scheme work fine! Cloud FITS are not yet supported.
    cache: None, bool, or ``"update"``, optional
        Cache file after download. If ``possible_uri`` is a
        URL, ``cache`` may be a boolean or ``"update"``, see documentation for
        `~astropy.utils.data.download_file` for details. If cache is None,
        the file is cached and a warning is raised suggesting to set ``cache``
        explicitly in the future.
    local_path : str, optional
        Save the downloaded file to this path. Default is to
        save the file with its remote filename in the current
        working directory. This is only used if data is requested
        from `astroquery.mast`.
    timeout : float, optional
        If downloading from a remote URI, set the timeout limit for
        remote requests in seconds (passed to
        `~astropy.utils.data.download_file` or
        `~astroquery.mast.Conf.timeout`).
    fsspec_filesystem : `fsspec.spec.AbstractFileSystem` or None, optional
        If credentialed access is required for an S3 resource, pass in
        an instance of ``fsspec.filesystem('s3', ...)`` or `s3fs.core.S3FileSystem`
        initialized with an AWS ``profile``, or ``key`` and ``secret``. See the
        `s3fs documentation <https://s3fs.readthedocs.io/en/latest/#credentials>`_
        for more details.
    dryrun : bool
        Set to `True` to skip downloading data from MAST.
        This is only used for debugging.

    Returns
    -------
    possible_uri : str or other
        If ``possible_uri`` cannot be retrieved as a URI, returns the input argument
        unchanged. If ``possible_uri`` can be retrieved as a URI, returns the
        local path to the downloaded file.
    """

    if not isinstance(possible_uri, str):
        # only try to parse strings:
        return possible_uri

    if os.path.exists(possible_uri):
        # don't try to parse file paths:
        return possible_uri

    if os.environ.get("JDAVIZ_START_DIR", ""):
        # avoiding creating local paths in a tmp dir when in standalone:
        local_path = os.path.join(os.environ["JDAVIZ_START_DIR"], local_path)

    timeout = int(timeout) if timeout is not None else timeout
    parsed_uri = urlparse(possible_uri)

    cache_none_msg = (
        "You may be querying for a remote file "
        f"at '{possible_uri}', but the `cache` argument was not used."
        f"Unless you set `cache` "
        f"explicitly, remote files will be cached locally and "
        f"this warning will be raised."
    )

    local_path_msg = (
        f"You requested to cache data to the `local_path`='{local_path}'. This "
        f"keyword argument is supported for downloads of MAST URIs via astroquery, "
        f"but since the remote file at '{possible_uri}' will be downloaded "
        f"using `astropy.utils.data.download_file`, the file will be "
        f"stored in the astropy download cache instead."
    )

    cache_warning = False
    if cache is None:
        cache = True
        cache_warning = True

    if parsed_uri.scheme.lower() == 'mast':
        if cache_warning:
            warnings.warn(cache_none_msg, UserWarning)

        if local_path is not None and os.path.isdir(local_path):
            # if you give a directory, save the file there with default name:
            # os.path.sep does not work because on windows that is a back slash
            # and this web path needs to be split with a forward slash
            local_path = os.path.join(local_path, parsed_uri.path.split('/')[-1])

        if not dryrun:
            with conf.set_temp('timeout', timeout):
                (status, msg, url) = Observations.download_file(
                    possible_uri, cache=cache, local_path=local_path
                )
        else:
            status = "COMPLETE"

        if status != 'COMPLETE':
            # pass along the error message from astroquery if the
            # data were not successfully downloaded:
            raise ValueError(
                f"Failed query for URI '{possible_uri}' at '{url}';\n{msg}"
            )

        if local_path is None:
            # if not specified, this is the default location:
            # os.path.sep does not work because on Windows that is a backslash
            # and this web path needs to be split with a forward slash
            local_path = os.path.join(os.getcwd(), parsed_uri.path.split('/')[-1])
        return local_path

    elif parsed_uri.scheme.lower() == 's3':
        # this dir will be created if it doesn't exist:
        s3_download_dir = './s3_downloads/'
        local_cache_name = os.path.join(
            s3_download_dir,
            os.path.basename(possible_uri)
        )

        # download the S3 object to local path, if needed:
        if not os.path.exists(local_cache_name):
            if fsspec_filesystem is None:
                # assume anonymous access:
                fsspec_filesystem = fsspec.filesystem('s3', anon=True)

            os.makedirs(s3_download_dir, exist_ok=True)
            fsspec_filesystem.get(possible_uri, local_cache_name)

        return local_cache_name

    elif parsed_uri.scheme.lower() in ('http', 'https', 'ftp'):
        if cache_warning:
            warnings.warn(cache_none_msg, UserWarning)

        if local_path not in (os.curdir, None):
            warnings.warn(local_path_msg, UserWarning)

        from urllib.error import HTTPError as UrllibHTTPError
        try:
            return download_file(possible_uri, cache=cache, timeout=timeout)
        except UrllibHTTPError as e:
            # Explicitly close the HTTP response body to prevent ResourceWarning
            # in Python 3.14+ where unclosed HTTPError responses trigger warnings.
            e.close()
            raise

    elif parsed_uri.scheme == '':
        raise ValueError(f"The input file '{possible_uri}' cannot be parsed as a "
                         f"URL or URI, and no existing local file is available "
                         f"at this path.")

    else:
        raise ValueError(f"URI {possible_uri} with scheme {parsed_uri.scheme} is not "
                         f"currently supported.")


def layer_is_2d(layer):
    # returns True for subclasses of BaseData with ndim=2, both for
    # layers that are WCS-only as well as images containing data:
    return isinstance(layer, BaseData) and layer.ndim == 2


def layer_is_2d_spectrum(layer):
    # returns True for 2D spectrum data (one spectral and one
    # cross-dispersion axis) rather than a spatial image.
    if not layer_is_2d(layer):
        return False
    if layer.meta.get('_importer') == 'Spectrum2DImporter':
        return True
    return any((getattr(comp, '_component_type', None) or '').startswith('spectral_axis')
               for comp in layer.components)


def layer_is_3d(layer):
    # returns True for subclasses of BaseData with ndim=3:
    return isinstance(layer, BaseData) and layer.ndim == 3


def layer_is_2d_or_3d(layer):
    return isinstance(layer, BaseData) and layer.ndim in (2, 3)


def layer_is_image_data(layer):
    return layer_is_2d_or_3d(layer) and not layer.meta.get(_wcs_only_label, False)


def layer_is_wcs_only(layer):
    return layer_is_2d(layer) and layer.meta.get(_wcs_only_label, False)


def get_wcs_only_layer_labels(app):
    return [data.label for data in app.data_collection
            if layer_is_wcs_only(data)]


def hst_obstype(hdulist):
    """Return the HST observation type from the ``OBSTYPE`` keyword.

    Some HST products share file suffixes/structure between imaging and
    spectroscopic observations (e.g. STIS sx2/raw, WFC3/IR grism drz),
    and their per-extension WCS is not always sufficient to distinguish the two.
    The ``OBSTYPE`` keyword is used instead.

    Parameters
    ----------
    hdulist : `astropy.io.fits.HDUList`
        The HDUList to inspect.

    Returns
    -------
    str or None
        ``'imaging'`` or ``'spectroscopic'`` for HST products with a recognized
        ``OBSTYPE``, otherwise ``None`` (including for non-HST data).
    """
    if not isinstance(hdulist, fits.HDUList) or len(hdulist) == 0:
        return None

    primary_header = hdulist[0].header
    if str(primary_header.get('TELESCOP', '')).strip().lower() != 'hst':
        return None

    obstype = str(primary_header.get('OBSTYPE', '')).strip().lower()
    if obstype in ('imaging', 'spectroscopic'):
        return obstype

    return None


def wcs_is_spectral(wcs):
    if wcs is None:
        return False
    # NOTE: this may need further generalization for the GWCS but non-specutils case
    # or for the spectral cube case
    has_spectral_type = [ctype for ctype in wcs.world_axis_physical_types if
                         ctype is not None and ctype[0:3] == 'em.']
    return (isinstance(wcs, SpectralGWCS) or getattr(wcs, 'has_spectral', False) or
            len(has_spectral_type))


def get_top_layer_index(viewer):
    """Get index of the top visible image layer in a viewer.
    This is because when blinked, first layer might not be top visible layer.

    """
    # exclude children of layer associations
    associations = viewer.jdaviz_app._data_associations

    visible_image_layers = [
        i for i, lyr in enumerate(viewer.state.layers)
        if (
            lyr.visible and
            layer_is_image_data(lyr.layer) and
            # check that this layer is a root, without parents:
            associations[lyr.layer.label]['parent'] is None
        )
    ]

    if len(visible_image_layers):
        return visible_image_layers[-1]
    return None


def get_reference_image_data(app, viewer_id=None):
    """
    Return the current reference data in the given image viewer and its index.
    By default, the first viewer is used.
    """
    if viewer_id is None:
        if len(image_viewers := app.get_viewers_of_cls('ImvizImageView')) > 0:
            refdata = image_viewers[0].state.reference_data
        else:
            refdata = None
    else:
        viewer = app.get_viewer_by_id(viewer_id)
        refdata = viewer.state.reference_data

    if refdata is not None:
        iref = app.data_collection.index(refdata)
        return refdata, iref

    return None, -1


def escape_brackets(s):
    # Replace [ with [[] and ] with []]
    return re.sub(r'([\[\]])', r'[\1]', s)


def has_wildcard(s):
    """Check if the string contains any shell-style wildcards: * or ?."""
    return bool(re.search(r'[\*\?]', s))


def wildcard_match(obj, value, choices=None):
    """
    Wrapper that handles both single string and list/tuple of strings as inputs for ``value``.

    Returns a list of strings from ``obj.choices`` that match the wildcard pattern(s)
    in ``value``. If no matches are found, returns a list containing ``value`` itself.

    .. note::
       ``fnmatch`` provides support for all Unix style wildcards including ``*``, ``?``.
       We do not check for '[seq]`` and '[!seq]' because image extensions as we handle them
       contain brackets.

    Parameters
    ----------
    obj : object
        An object with attributes ``choices`` and potentially ``multiselect``.

    value : str or list or tuple
        A string or list/tuple of strings to match against choices.
        Each string may contain Unix shell-style wildcards.

    choices : list of str, optional
        A list of strings to match against. If not provided,
        ``obj.choices`` will be used.

    Returns
    -------
    list of str
        A list of matched strings or ``value``/``[value]`` if no matches found.
    """
    def wildcard_match_str(internal_choices, internal_value):
        # Assume we want to escape brackets as in the case of images with
        # multiple extensions
        internal_value = escape_brackets(internal_value)
        matched = fnmatch.filter(internal_choices, internal_value)
        if len(matched) == 0:
            matched = [internal_value]
        return matched

    def wildcard_match_list_of_str(internal_choices, internal_value):
        matched = []
        for v in internal_value:
            if isinstance(v, str) and has_wildcard(v):
                # Check for wildcard matches
                matched.extend(wildcard_match_str(internal_choices, v))
            else:
                # Append as-is
                matched.append(v)

        # Remove duplicates while preserving order
        return list(dict.fromkeys(matched))

    if choices is None:
        choices = getattr(obj, 'choices', None)
        if choices is None:
            return value

    # Convert value to an iterable for checking, but don't iterate over string characters
    value_to_check = [value] if isinstance(value, str) else value

    # Check if any item contains wildcards
    if (getattr(obj, 'allow_multiselect', False)
            and any(has_wildcard(v) for v in value_to_check if isinstance(v, str))):
        if isinstance(value, str):
            obj.multiselect = True
            value = wildcard_match_str(choices, value)

        elif isinstance(value, (list, tuple)):
            obj.multiselect = True
            value = wildcard_match_list_of_str(choices, value)

    # If only '*' wildcards are left meaning that nothing matched, return empty selection.
    # Basically, '*' of empty should return empty---we don't want to error out. For other
    # patterns like 'foo*' not matching anything, we use the error to notify the user of no match.
    # e.g. value == ['*'] or ['*', '*'], choices == [] -> match == [] (rather than ['*'])
    # Check if all items in the result are '*' wildcards (avoid iterating over string characters)
    if isinstance(value, str):
        all_wildcards = (value == '*')
    elif isinstance(value, (list, tuple)):
        all_wildcards = all(v == '*' for v in value if isinstance(v, str))
    else:
        all_wildcards = False

    if all_wildcards:
        value = [] if getattr(obj, 'multiselect', False) else ''

    return value


def att_to_componentid(att_helper, att):
    # get a glue state component id from an attribute helper and an attribute name
    for choice in att_helper.choices:
        if str(choice) == att:
            return choice
    raise ValueError(f"Could not find component ID for attribute '{att}'")


def parallelize_calculation(workers, collect_result_callback, n_cpu=mp.cpu_count() - 1):
    """
    Function to perform parallel processing with joblib.
    The function takes a list of callables (functions with no arguments
    that return a result) and executes them in parallel.
    The results of each callable are passed to a callback function for collection.

    Parameters
    ----------
    workers : worker type object
        The function to be called within the parallel backend context.
    collect_result_callback : function
        A callback function to collect the results of each worker.
    n_cpu : int
        The number of CPU cores to use for parallel processing.
        Defaults to the total number of available CPU cores - 1.
    """
    results = Parallel(n_jobs=n_cpu)(delayed(worker)() for worker in workers)
    _ = [collect_result_callback(r) for r in results]


def _clean_data_for_hash(data):
    """
    Extract and return the array from the data object for hashing.
    The function checks for common attributes like 'flux' or 'data' to
    extract the relevant array. If the data is an `astropy.units.Quantity`,
    it extracts the value and records the unit. If the array is a masked
    array, it separates the mask and data for hashing.

    Parameters
    ----------
    data : object
        The data object from which to extract the array for hashing.

    Returns
    -------
    target_for_hash : array-like
        The extracted array to be used for hashing.
    """
    new_data = data
    if hasattr(data, 'flux'):
        new_data = data.flux
    elif hasattr(data, 'data'):
        new_data = data.data

    unit_str = getattr(data, 'unit', None) or getattr(new_data, 'unit', None)
    unit_str = str(unit_str) if unit_str is not None else None

    data_mask = getattr(data, 'mask', None)
    data_mask = data_mask if data_mask is not None else getattr(new_data, 'mask', None)
    try:
        mask_arr = np.ascontiguousarray(data_mask).astype('uint8') if data_mask is not None else None  # noqa
    except TypeError:
        mask_arr = None

    try:
        arr = np.ascontiguousarray(new_data)
    except ValueError:
        arr = None

    return arr, mask_arr, unit_str


def create_data_hash(input_data):
    """
    Create and return a deterministic hash for the provided data.
    The function supports various input types including numpy arrays,
    astropy Quantities, strings, and specutils Spectrum objects. If the input
    is `None` or of an unsupported type (e.g., a plain number), the function
    returns `None`.

    Parameters
    ----------
    input_data : array-like, str, `astropy.units.Quantity`, `specutils.Spectrum1D`, or None
        The data to hash. If a list or tuple, it may contain arrays or strings.
        If `astropy.units.Quantity`, the unit is included in the hash.
        If `None`, the function returns `None`.

    Returns
    -------
    str or None
        A hexadecimal string representing the SHA-256 hash of the data,
        or `None` if 'input_data' is `None` or of an unsupported type
        (e.g., a plain number).
    """
    # Initialize hasher and include shape/dtype to avoid collisions
    # Use blake2b and shorter digest for speed
    arr, mask_arr, unit_str = _clean_data_for_hash(input_data)
    try:
        valid_arr_check = np.any(arr)
    except TypeError:
        # np.any(arr) may fail on some data types
        valid_arr_check = any([bool(a) for a in arr])

    if not valid_arr_check:
        return None

    hasher = hashlib.blake2b(digest_size=16)
    hasher.update(f'shape:{arr.shape};dtype:{arr.dtype.str}'.encode())
    if unit_str is not None:
        hasher.update(f';unit:{unit_str}'.encode())

    # Hash the main array buffer in chunks via memoryview if possible
    try:
        mv = memoryview(arr).cast('B')
    except (TypeError, ValueError):
        # TypeError: memoryview doesn't support this type
        # ValueError: structured arrays with special chars in field names (e.g., ':')
        # Fallback - arr.tobytes() will create a copy but should work
        try:
            hasher.update(arr.tobytes())
        except (AttributeError, TypeError, ValueError, MemoryError) as err:
            raise RuntimeError(f'Could not obtain bytes for hashing: {err}')
        # include mask if present
        if mask_arr is not None:
            try:
                hasher.update(b';mask:')
                hasher.update(np.ascontiguousarray(mask_arr).tobytes())
            except (AttributeError, TypeError, ValueError, MemoryError):
                # best effort: ignore mask if it cannot be serialized
                pass
        return hasher.hexdigest()

    chunk = 1024 * 1024
    n = len(mv)
    for i in range(0, n, chunk):
        hasher.update(mv[i:i + chunk])

    # Include mask bytes if present
    if mask_arr is not None:
        try:
            hasher.update(b';mask:')
            mv_mask = memoryview(mask_arr).cast('B')
            nm = len(mv_mask)
            for i in range(0, nm, chunk):
                hasher.update(mv_mask[i:i + chunk])
        except (TypeError, ValueError):
            # ignore mask-related failures; hash already includes data
            pass

    return hasher.hexdigest()


# Add new and inverse colormaps to Glue global state. Also see ColormapRegistry in
# https://github.com/glue-viz/glue/blob/main/glue/config.py
new_cms = (['Rainbow', cm.rainbow],
           ['Seismic', cm.seismic],
           ['Reversed: Gray', cm.gray_r],
           ['Reversed: Viridis', cm.viridis_r],
           ['Reversed: Plasma', cm.plasma_r],
           ['Reversed: Inferno', cm.inferno_r],
           ['Reversed: Magma', cm.magma_r],
           ['Reversed: Hot', cm.hot_r],
           ['Reversed: Rainbow', cm.rainbow_r])
for cur_cm in new_cms:
    if cur_cm not in glue_colormaps.members:
        glue_colormaps.add(*cur_cm)


def _register_random_cmap(
    cmap_name,
    bkg_color=[0, 0, 0],
    bkg_alpha=1,
    seed=42,
    ncolors=10_000
):
    """
    Custom random colormap, useful for rendering image
    segmentation maps. The default background for
    `label==0` is *transparent*. If the segmentation map
    contains more than 10,000 labels, adjust the `ncolors`
    kwarg to ensure uniqueness.
    """
    # photutils 3.0 renamed ncolors to n_colors, and 3.2 renamed seed to rng
    ncolors_name = 'n_colors' if PHOTUTILS_GE_3 else 'ncolors'
    seed_name = 'rng' if 'rng' in signature(make_random_cmap).parameters else 'seed'
    cmap = make_random_cmap(**{ncolors_name: ncolors, seed_name: seed})
    cmap.colors[0] = bkg_color + [bkg_alpha]
    cmap.name = cmap_name
    glue_colormaps.add(cmap_name, cmap)


_register_random_cmap('Random', bkg_alpha=1)


# give UI access to sampled version of the available colormap choices
def _hex_for_cmap(cmap):
    N = 50
    cm_sampled = cmap.resampled(N)
    return [mpl_colors.to_hex(cm_sampled(i)) for i in range(N)]


cmap_samples = {cmap[1].name: _hex_for_cmap(cmap[1]) for cmap in glue_colormaps.members}


def closest_point_on_segment(px, py, x1, y1, x2, y2):
    """
    Find the closest point on a line segment to a reference point.

    Parameters
    ----------
    px : float
        X coordinate of the reference point.
    py : float
        Y coordinate of the reference point.
    x1, y1, x2, y2 : array-like
        Coordinates of the line segment endpoints.

    Returns
    -------
    closest_x, closest_y : ndarray
        Coordinates of the closest points on the segments.
    """
    dx = x2 - x1
    dy = y2 - y1
    len_sq = dx**2 + dy**2

    t = np.clip(((px - x1) * dx + (py - y1) * dy) / len_sq, 0, 1)

    closest_x = x1 + t * dx
    closest_y = y1 + t * dy

    return closest_x, closest_y


def find_closest_polygon_mark(px, py, marks):
    """
    Find the closest mark to a click point and return its observation index.

    Parameters
    ----------
    px : float
        X coordinate of the reference point.
    py : float
        Y coordinate of the reference point.
    marks : list of RegionOverlay
        List of mark objects to compare against the given point.

    Returns
    -------
    closest_idx : int or None
        The observation index of the closest mark, or None if no marks.
    """
    min_dist = float('inf')
    closest_idx = None

    for mark in marks:
        x_coords = np.array(mark.x)
        y_coords = np.array(mark.y)

        if len(x_coords) == 0 or len(y_coords) == 0:
            continue

        x1 = x_coords
        x2 = np.roll(x_coords, -1)
        y1 = y_coords
        y2 = np.roll(y_coords, -1)

        closest_xs, closest_ys = closest_point_on_segment(px, py, x1, y1, x2, y2)
        dist = (closest_xs - px)**2 + (closest_ys - py)**2

        min_idx = np.argmin(dist)
        min_dist_for_this_mark = dist[min_idx]

        if min_dist_for_this_mark < min_dist:
            min_dist = min_dist_for_this_mark
            closest_idx = mark.label

    return closest_idx


def find_polygon_mark_with_skewer(px, py, viewer, marks):
    """
    Spherical (great-circle) selection: only selects if the click is INSIDE a mark.
    If multiple marks contain the click, returns all of them.

    Parameters
    ----------
    px : float
        X coordinate of the click in pixel space.
    py : float
        Y coordinate of the click in pixel space.
    viewer : JdavizViewer
        The viewer instance where the click occurred.
    marks : list of RegionOverlay
        List of mark objects to check.

    Returns
    -------
    chosen_labels : list of int or None
        List of observation indices for all marks containing the click,
        or None if no marks contain it.
    """
    # Convert pixel coordinates to sky coordinates (ICRS)
    skycoord_icrs = viewer.state.reference_data.coords.pixel_to_world(px, py).icrs
    ra_deg = skycoord_icrs.ra.deg
    dec_deg = skycoord_icrs.dec.deg

    containing_labels = []

    for mark in marks:
        label = mark.label
        x_pix = np.asarray(mark.x)
        y_pix = np.asarray(mark.y)

        if len(x_pix) == 0 or len(y_pix) == 0:
            continue

        # Drop duplicate closing vertex if present
        if len(x_pix) > 1 and x_pix[0] == x_pix[-1] and y_pix[0] == y_pix[-1]:
            x_pix = x_pix[:-1]
            y_pix = y_pix[:-1]

        # Convert mark vertices to sky coordinates
        verts_icrs = viewer.state.reference_data.coords.pixel_to_world(x_pix, y_pix).icrs
        spherical_polygon = SphericalPolygon.from_lonlat(
            verts_icrs.ra.deg, verts_icrs.dec.deg, degrees=True)

        # Check if the click point is inside this polygon
        if spherical_polygon.contains_lonlat(ra_deg, dec_deg, degrees=True):
            containing_labels.append(label)

    # Return all footprints that contain the click point
    if containing_labels:
        return containing_labels

    return None


def describe_connection_error(exc):
    """Return a brief message for the loader, or None for unrelated errors."""
    network_errors = (ConnectionError, request_errors.ConnectionError,
                      urllib3_errors.NewConnectionError)
    timeouts = (TimeoutError, AstroqueryTimeoutError, request_errors.Timeout,
                urllib3_errors.TimeoutError)
    network_errnos = (errno.ENETDOWN, errno.ENETUNREACH, errno.ENETRESET,
                      errno.EHOSTDOWN, errno.EHOSTUNREACH)

    network_msg = None
    seen = set()

    # walk through the exception chain to find the root network-related error
    while isinstance(exc, Exception) and id(exc) not in seen:
        seen.add(id(exc))

        if isinstance(exc, NameResolveError) and str(exc).startswith('All Sesame queries failed'):
            return "Could not reach the Sesame name resolution service"

        if isinstance(exc, request_errors.HTTPError):
            # TAP sometimes supplies only "Error 503: ..." instead of a response
            status = getattr(exc.response, 'status_code', None)
            if status is None and (match := re.match(r'(?:Error )?(\d{3})\b', str(exc))):
                status = int(match[1])
            if status in (408, 429) or status in range(500, 600):
                return f"HTTP {status}: {responses.get(status, 'Server error')}"
            return None

        if isinstance(exc, socket.gaierror):
            # service hostnames are hard-coded, so a failed lookup usually means the user is offline
            return "DNS lookup failed, check your network connection"

        if isinstance(exc, (ssl.SSLError, request_errors.SSLError, urllib3_errors.SSLError)):
            return "SSL connection failed"

        if isinstance(exc, timeouts) and not isinstance(exc, urllib3_errors.NewConnectionError):
            return "Connection timed out"

        if isinstance(exc, network_errors) or getattr(exc, 'errno', None) in network_errnos:
            network_msg = "Check your network connection"

        # move down the chain
        context = None if exc.__suppress_context__ else exc.__context__
        # PyVO uses `cause` instead of `__cause__` for some exceptions, so we check both
        exc = exc.__cause__ or getattr(exc, 'cause', None) or context

    return network_msg
