"""Helpers for adding vertical line layers to bqplot viewers."""

import numpy as np
from glue.viewers.common.line_layers import BaseLineLayerArtist, add_line_layer
from glue_jupyter.bqplot.common.line_layers import BqplotVerticalLineLayerArtist


class ComputedVerticalLineLayerArtist(BqplotVerticalLineLayerArtist):
    """Vertical lines using ``viewer.line_layer_positions(layer)`` in x-axis units."""

    def compute_line_positions(self):
        positions = np.asarray(self.view.line_layer_positions(self.layer)).ravel()
        return np.unique(positions[np.isfinite(positions)])


def is_line_layer(viewer, data):
    return any(isinstance(artist, BaseLineLayerArtist) and artist.layer is data
               for artist in viewer.layers)


def add_vertical_line_layer(viewer, data, color=None, alpha=None, artist_cls=None, **layer_state):
    """Add and style a native vertical line layer."""
    if artist_cls is None:
        artist_cls = BqplotVerticalLineLayerArtist
    artist = add_line_layer(viewer, data, artist_cls)
    for attr, value in dict(layer_state, color=color, alpha=alpha).items():
        if value is not None and hasattr(artist.state, attr):
            setattr(artist.state, attr, value)
    return artist
