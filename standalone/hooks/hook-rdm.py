from PyInstaller.utils.hooks import collect_data_files, copy_metadata

datas = collect_data_files('roman_datamodels')
datas += copy_metadata('roman_datamodels')
