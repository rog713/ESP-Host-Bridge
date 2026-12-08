# board/ is the only hardware-specific code; state/ and ui/ are plain C (+ LVGL) and never call ESP-IDF, so the same
# files build for the Mac tests (tests/run_host_tests.py) and for WebAssembly.
idf_component_register(
    SRCS
        "app_main.c"
        "app_core.c"
        "board/board_display.c"
        "board/board_touch.c"
        "board/lvgl_mem_psram.c"
        "link/core_tx.c"
        "link/dev_info.c"
        "link/hb1.c"
        "link/layout_rx.c"
        "link/link_usb.c"
        "link/shot_tx.c"
        "link/update_rx.c"
        "net/wifi.c"
        "net/wol_packet.c"
        "settings/settings_store.c"
        "state/hk_b64.c"
        "state/hk_cmd.c"
        "state/hk_ctl.c"
        "state/hk_layout.c"
        "state/hk_settings.c"
        "state/hk_shot.c"
        "state/hk_state.c"
        "ui/fonts/ui_font_data.c"
        "ui/ui_core.c"
        "ui/ui_bezel.c"
        "ui/ui_custom.c"
        "ui/ui_dots.c"
        "ui/ui_home.c"
        "ui/ui_info.c"
        "ui/ui_overlays.c"
        "ui/ui_particles_core.c"
        "ui/ui_settings.c"
        "ui/ui_theme.c"
        "ui/ui_workloads.c"
    INCLUDE_DIRS "."
    # Whole archive: LVGL's library calls the allocator in board/lvgl_mem_psram.c, which nothing in main calls, so a
    # plain static link would leave it out.
    WHOLE_ARCHIVE
    PRIV_INCLUDE_DIRS "link" "board" "ui" "state" "net" "settings"
    PRIV_REQUIRES
        app_update
        esp_app_format
        esp_driver_gpio
        esp_driver_i2c
        esp_driver_spi
        esp_driver_usb_serial_jtag
        esp_event
        esp_lcd
        esp_netif
        esp_partition
        esp_timer
        esp_wifi
        espcoredump
        spi_flash
        lwip
        mbedtls
        nvs_flash
)
