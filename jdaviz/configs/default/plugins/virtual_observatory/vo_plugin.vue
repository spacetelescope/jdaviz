<template>
  <j-tray-plugin
    :copy_api_icon="copy_api_icon"
    description='Download a data product from the Virtual Observatory'
    :link="'https://www.ivoa.net/astronomers/index.html'"
    :popout_button="popout_button">

    <j-flex-row>
      <v-alert type="info">
        Virtual Observatory support has been moved to the loaders infrastructure.
      </v-alert>
    </j-flex-row>
  </j-tray-plugin>
</template>

