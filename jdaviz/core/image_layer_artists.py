from glue_jupyter.bqplot.image.layer_artist import BqplotImageSubsetLayerArtist

__all__ = ['JdavizImageSubsetLayerArtist']


class JdavizImageSubsetLayerArtist(BqplotImageSubsetLayerArtist):
    """
    Image subset layer artist that ignores relayed ``layers`` changes.

    The viewer state's ``layers`` list re-broadcasts every change on every layer
    state, so upstream every subset artist re-runs ``_update_image`` (and
    snapshots the full viewer/layer state) whenever any layer changes.
    """

    def _update_image(self, force=False, **kwargs):
        # Changes to this layer arrive through self.state; changes to other
        # layers don't affect how this subset is drawn.
        if not force and kwargs.keys() == {'layers'}:
            return
        super()._update_image(force=force, **kwargs)