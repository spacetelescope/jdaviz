.. _loaders-format-2d-spectrum:
.. rst-class:: section-icon-mdi-plus-box

:data-types: 2d

***************************
2D Spectrum Format
***************************

Load two-dimensional spectroscopic data.

Overview
========

The 2D Spectrum format is used for loading spectroscopic data where the flux varies
along two dimensions - typically the dispersion (wavelength) direction and the
spatial (cross-dispersion) direction.

Usage
=====

.. code-block:: python

    import jdaviz
    jdaviz.show()

    # Load a 2D spectrum
    jdaviz.load('spectrum2d.fits', format='2D Spectrum')

Data Requirements
=================

The data should be a 2D array where:

- One axis represents the spectral (dispersion) direction
- The other axis represents the spatial (cross-dispersion) direction
- Pixel values represent flux measurements

Common examples include long-slit spectroscopy and grism spectroscopy data.

Supported File Formats
======================

- FITS files with 2D spectral images
- JWST pipeline products (s2d files)
- HST grism data

2D spectra can also be loaded from Python objects that represent 2D arrays,
such as NumPy arrays or other array-like structures. See :ref:`loaders-source-python-object` for more information.

UI Access
=========

.. guidestar-demo:: _static/jdaviz-wireframe.html
   :repeat: false
   :init-steps-json: [{"action":"disable-toolbar-except","value":"loaders"}]
   :steps-json: [{"action": "show-sidebar", "value": "loaders", "delay": 1500, "caption": "Open the data loader"}, {"action": "select-dropdown", "value": "Format:2D Spectrum", "delay": 1000, "caption": "Set format to 2D Spectrum"}, {"action": "highlight", "target": "#format-select", "delay": 1500}]

See Also
========

- :ref:`loaders-source-python-object` - For information on loading 2D spectra from Python objects
- :ref:`viewers-spectrum_2d` - For information on displaying 2D spectra
- :ref:`plugins-spectral_extraction_2d` - For extracting 1D spectra from 2D data
