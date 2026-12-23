from astropy import units as u

from glue_jupyter.utils import debounced
from pyvo import registry
from pyvo.dal.exceptions import DALFormatError
from pyvo.utils.vocabularies import VocabularyError
from requests.exceptions import ConnectionError as RequestConnectionError
from traitlets import Bool, Any, List, Unicode, observe

from jdaviz.core.registries import loader_resolver_registry
from jdaviz.core.template_mixin import (
    SelectPluginComponent,
    with_spinner,
)
from jdaviz.core.loaders.resolvers import BaseConeSearchResolver
from jdaviz.core.user_api import LoaderUserApi


__all__ = ["VOResolver"]

VO_PROTOCOL = {"Image": {'protocol': 'sia', 'size_arg': 'size'},
               "Spectrum": {'protocol': 'ssa', 'size_arg': 'diameter'},
               "Catalog": {'protocol': 'scs', 'size_arg': 'radius'}}


@loader_resolver_registry("virtual observatory")
class VOResolver(BaseConeSearchResolver):
    template_file = __file__, "vo.vue"

    producttype_selected = Unicode("Image").tag(sync=True)
    producttype_choices = List(list({"label": type} for type in VO_PROTOCOL.keys())).tag(sync=True)

    waveband_items = List().tag(sync=True)
    waveband_selected = Any().tag(sync=True)  # Any to accept Nonetype
    resource_filter_coverage = Bool(False).tag(sync=True)
    resource_items = List([]).tag(sync=True)
    resource_selected = Any().tag(sync=True)  # Any to accept Nonetype
    resources_loading = Bool(False).tag(sync=True)
    _last_viewer_region = None

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        self.producttype = SelectPluginComponent(
            self, items="producttype_choices", selected="producttype_selected"
        )

        # Waveband properties to filter available registry resources
        self.waveband = SelectPluginComponent(
            self, items="waveband_items", selected="waveband_selected"
        )

        # How often are we really discovering a new astronomical messenger?
        # I think we can hard code this.
        self.waveband.choices = ['photon', 'radio', 'millimeter', 'infrared', 'optical',
                                 'uv', 'euv', 'x-ray', 'gamma-ray', 'neutrino']

        self.waveband_selected = ""

        self._full_registry_results = None
        self.resource_selected = ""
        self.resource = SelectPluginComponent(
            self, items="resource_items", selected="resource_selected"
        )
        self.resource.choices = []

    @property
    def user_api(self):
        return LoaderUserApi(
            self,
            expose=[
                "producttype", "search_input", "viewer", "coordframe",
                "radius", "radius_unit",
                "source",
                "catalog", "catalog_subset", "catalog_col_type", "catalog_name_col",
                "query_progress",
                "resource_filter_coverage", "waveband", "resource",
                "max_results",
                "query_archive",
                "dataset", "ra_key", "dec_key",
                "coord_follow_viewer_pan", "radius_sync_with_viewer_fov"
            ],
        )

    @property
    def _query_archive_label(self):
        return self.resource_selected

    @staticmethod
    def _registry_search(*constraints):
        """
        Search the VO registry for resources matching ``constraints``.

        Split out from `query_registry_resources` to mirror `_query_single_coord`.
        Doing so also allows for easier testing.
        """
        return registry.search(*constraints)

    @observe("source", "coordframe_selected", "radius", "radius_unit_selected", "viewer_fov_error")
    def _on_region_changed(self, change):
        """Handle changes to the region parameters to requery resources when necessary."""
        if not self.resource_filter_coverage or not self.waveband_selected:
            return

        if self.viewer_fov_error or not self.source:
            self._clear_resources()
        else:
            self.query_registry_resources()

    def _clear_resources(self):
        self._last_viewer_region = None
        self.resource.choices = []
        self.resource_selected = ""

    @observe("producttype_selected", "waveband_selected", "resource_filter_coverage")
    @with_spinner(spinner_traitlet="resources_loading")
    def query_registry_resources(self, event=None):
        """
        Query Virtual Observatory registry for all services
        that serve data in that waveband around the source.
        Then update the dropdown accordingly.
        """
        # If waveband was changed to nothing, immediately quit
        # Don't throw an error due to trigger by plugin init
        if not self.waveband_selected:
            return

        # FloatHandleEmpty also accepts incomplete values while editing the radius
        if self.resource_filter_coverage and (self.viewer_fov_error or
                                              self.radius in (None, '', '.')):
            self._clear_resources()
            return

        # Can't filter by coverage if we don't have a source to filter on
        if self.resource_filter_coverage and not self.source:
            error_msg = (
                "Source is required for registry querying when coverage filtering is enabled. "
                + (
                    "Please enter your coordinates above "
                    if self.search_input_selected != 'Viewer'
                    else f"Load data into viewer {self.viewer} first before querying "
                )
                + "or disable coverage filtering."
            )
            self._loader_message(error_msg, color="error",
                                 traceback=ValueError(error_msg), history=True, raise_msg=True)

        radius = (self.radius * u.Unit(self.radius_unit.selected)
                  if self.resource_filter_coverage else None)
        # compare regions to avoid duplicate/unnecessary queries
        region = None
        if self.resource_filter_coverage and self.search_input_selected == 'Viewer':
            region = (self.producttype_selected, self.waveband_selected, self.source,
                      self.coordframe_selected, round(radius.to_value(u.deg), 8))
            if region == self._last_viewer_region:
                return

        previous_resource = self.resource_selected
        self._clear_resources()
        self._clear_loader_messages()

        # Resolve the coordinate used for coverage filtering before querying the registry.
        coord = None
        if self.resource_filter_coverage:
            coord = self._source_to_skycoord(add_loader_message=False)
            if coord is None:
                error_msg = f"Unable to resolve source coordinates: {self.source}"
                self._loader_message(error_msg, color="error",
                                     traceback=LookupError(error_msg), history=True, raise_msg=True)

        try:
            registry_args = [
                registry.Servicetype(VO_PROTOCOL[self.producttype_selected]['protocol']),
                registry.Waveband(self.waveband_selected),
            ]
            if self.resource_filter_coverage:
                # noinspection bad-argument-type
                registry_args.append(registry.Spatial((coord, radius), intersect="overlaps"))
            self._full_registry_results = self._registry_search(*registry_args)
            self.resource.choices = list(
                self._full_registry_results.getcolumn("short_name")
            )
            self._last_viewer_region = region
            if region is not None and previous_resource in self.resource.choices:
                self.resource_selected = previous_resource

            if not self.resource.choices:
                # otherwise the (empty) dropdown is the only indication of the outcome
                # TODO: no choices should also trigger the invalid 'This field is required'
                #  message beneath the dropdown but it doesn't happen until you try to make
                #  a selection on nothing.
                msg = f"No {self.waveband_selected} {self.producttype_selected.lower()} "\
                      "resources found in the VO registry"
                if self.resource_filter_coverage:
                    msg += (f" for source: {self.source}. "
                            f"Try a different waveband or product type, "
                            f"or disable coverage filtering.")
                else:
                    msg += ". Try a different waveband or product type."

                self._loader_message(msg, color='warning')

        except (DALFormatError, VocabularyError) as e:
            # HTTP Error 403 is being issued as a string as part of the
            # VocabularyError when the registry is having issues.
            # NOTE: VocabularyError does not carry a ``cause``.
            cause = getattr(e, 'cause', None)
            if type(cause) is RequestConnectionError or 'HTTP Error 403' in str(e):
                self._loader_message(
                    f"Can't connect to VO registry. Check your internet connection: {e}",
                    color="error", traceback=e, history=True, raise_msg=True
                )
            else:
                self._loader_message(f"An error occurred querying the VO Registry: {e}",
                                     color="error", traceback=e, history=True, raise_msg=True)
        except Exception as e:
            self._loader_message(f"An error occurred querying the VO Registry: {e}",
                                 color="error", traceback=e, history=True, raise_msg=True)

    def _query_single_coord(self, skycoord_center):
        """
        Query the selected VO resource for a single ``SkyCoord`` center.

        Returns an astropy Table (or None if the resource returned no results).
        """
        vo_service = self._full_registry_results[
            self.resource_selected
        ].get_service(service_type=VO_PROTOCOL[self.producttype_selected]['protocol'])
        # SIA takes the full width and SSA the diameter. SCS takes a radius.
        size_arg = VO_PROTOCOL[self.producttype_selected]['size_arg']
        size = self.radius if size_arg == 'radius' else 2 * self.radius
        search_kwargs = {size_arg: size * u.Unit(self.radius_unit.selected) if size > 0 else None}
        # search service using these coords.
        try:
            vo_results = vo_service.search(
                skycoord_center,
                **search_kwargs,
                format=("" if self.producttype_selected == "Catalog" else "fits"),
            )
        except Exception as e:  # nosec
            # Services are inconsistent in how they handle FORMAT. Whenever the failure looks
            # FORMAT related, retry once relying on the service default instead.
            # Any other query failure is reported by _query_single_coord_reporting.
            if "format" not in str(e).lower():
                raise
            vo_results = vo_service.search(skycoord_center, **search_kwargs)

        if len(vo_results) == 0:
            return None
        return vo_results.to_table()
