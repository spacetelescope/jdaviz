
.. _setup-desktop:

Standalone Desktop UI Installation
==================================

The standalone desktop application provides a native Jdaviz experience without requiring
a Python installation or Jupyter environment.

.. warning::

   The standalone app is actively in development and is not yet considered fully stable. 
   For large datasets or complex workflows, it is recommended to use the Jupyter-based version of Jdaviz.  
   If you encounter any issues, please open an issue on the `github repo <https://github.com/spacetelescope/jdaviz/issues>`_



Download and Installation Instructions 
--------------------------------------

All downloads are available on the latest `release <https://github.com/spacetelescope/jdaviz/releases/latest/>`_ page. 


Mac 
^^^
The Jdaviz standalone app is supported on macOS 14 (Sonoma) or higher. Currently, there is no automatic update capability.  
If you want to download the latest version, please remove the previous version first.


.. button-link::  https://github.com/spacetelescope/jdaviz/releases/latest/download/jdaviz-standalone-macosx.zip
    :color: primary
    :align: center
    :shadow:
    
    Download Jdaviz for MacOS
    
Jdaviz can be installed on macOS as a .dmg package from the downloadable .zipped package. After downloading, unzip the package, and 
then mount the disk image by clicking on the .dmg.  You will see the application, which you can then drag and drop into the Application folder 
using the provided shortcut (or you can drag and drop into any folder of your choice).  

.. image:: ../img/finder_window.png
    :alt: Create environment with Anaconda Navigator

You can now unmount the installer.  

Click the Jdaviz.app file to launch Jdaviz. If you see the message that "Jdaviz can't be opened as it is from an unidentified developer",
right click on the application, select Open, and press Accept to open the app.  


Windows and Linux
^^^^^^^^^^^^^^^^^
We maintain distributions for both Windows and Linux.

.. warning::
    The Windows and Linux standalone apps are less thoroughly tested than other ways of running Jdaviz. 
    If you run into any issues, please open an issue on the `github repo <https://github.com/spacetelescope/jdaviz/issues>`_ so we can investigate.

Windows
~~~~~~~
The Windows standalone app is supported on Windows 11 or higher.  Currently, there is no automatic update capability.  
If you want to download the latest version, please remove the previous version first.

.. note::
    If installing on Windows 11, you may need to disable antivirus software temporarily to allow the installation to complete.  
    If double clicking to open does not work after installation, try right clicking -> open the first time and/or run as administrator once before double clicking.

.. button-link::  https://github.com/spacetelescope/jdaviz/releases/latest/download/jdaviz-standalone-windows.zip
    :color: primary
    :align: center
    :shadow:
    
    Download Jdaviz for Windows

After downloading, unzip the package, and click to open the executable to launch Jdaviz.


Linux
~~~~~
The Linux standalone app is supported on Ubuntu 24.04 or higher. Currently, there is no automatic update capability.  
If you want to download the latest version, please remove the previous version first.

.. button-link::  https://github.com/spacetelescope/jdaviz/releases/latest/download/jdaviz-standalone-ubuntu.zip
    :color: primary
    :align: center
    :shadow:
    
    Download Jdaviz for Ubuntu

After downloading, unzip the package, and click to open the executable to launch Jdaviz.

