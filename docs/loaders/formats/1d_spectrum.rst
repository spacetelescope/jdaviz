.. _loaders-format-1d-spectrum:
.. rst-class:: section-icon-mdi-plus-box

:data-types: 1d

***************************
1D Spectrum Format
***************************

Load individual one-dimensional spectra.

Overview
========

The 1D Spectrum format is used for loading single spectroscopic observations where
the data varies along one dimension (typically wavelength or frequency).

Usage
=====

.. code-block:: python

    import jdaviz
    jdaviz.show()

    # Load a 1D spectrum
    jdaviz.load('spectrum.fits', format='1D Spectrum')

Data Requirements
=================

The data should contain:

- **Spectral axis**: Wavelength, frequency, or energy values
- **Flux**: The measured intensity at each spectral point
- **Uncertainty** (optional): Error or uncertainty values

Supported File Formats
======================

- FITS files with spectral data
- ASDF files that can be opened with `roman_datamodels <https://roman-datamodels.readthedocs.io/en/latest/>`_
- ECSV files with spectral columns

The loader automatically detects and parses standard spectroscopic data formats. 
Spectra can also be loaded from Python objects that represent 1D arrays, 
such as NumPy arrays or other array-like structures. See :ref:`loaders-source-python-object` for more information.

UI Access
=========

.. guidestar-demo:: _static/jdaviz-wireframe.html
   :repeat: false
   :init-steps-json: [{"action":"disable-toolbar-except","value":"loaders"}]
   :steps-json: [{"action": "show-sidebar", "value": "loaders", "delay": 1500, "caption": "Open the data loader"}, {"action": "select-dropdown", "value": "Format:1D Spectrum", "delay": 1000, "caption": "Set format to 1D Spectrum"}, {"action": "highlight", "target": "#format-select", "delay": 1500}]

See Also
========

- :ref:`loaders-source-python-object` - For information on loading 1D spectra from Python objects
- :ref:`viewers-spectrum_1d` - For information on displaying 1D spectra
- :ref:`plugins-gaussian_smooth` - For information on gaussian smoothing 1D spectra
