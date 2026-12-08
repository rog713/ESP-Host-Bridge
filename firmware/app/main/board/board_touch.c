// FT3168 touch controller (FocalTech FT63x6 family), polled over I2C by LVGL.
// A port of the reads ESPHome's ft63x6 driver makes. The chip refuses an occasional read (it NACKs while it
// changes power mode), so a failed read counts as "no touch" and is only counted, never logged per read, and every
// transfer has a short timeout so the LVGL task can never wait on the bus.
#include "board.h"

#include "driver/i2c_master.h"
#include "esp_check.h"
#include "esp_log.h"
#include "esp_lvgl_port.h"
#include "lvgl.h"

static const char *TAG = "board_touch";

#define FT_ADDR 0x38
#define FT_REG_DEVICE_MODE 0x00
#define FT_REG_TD_STATUS 0x02      // number of touches in the low nibble, then the first point's X and Y
#define FT_REG_THRESHOLD 0x80
#define FT_REG_RATE_ACTIVE 0x88
#define FT_REG_CHIP_ID 0xA3
#define FT_REG_FIRMWARE_ID 0xA6
#define FT_THRESHOLD 22            // ESPHome's default
#define FT_RATE_ACTIVE 0x0E        // as ESPHome sets it
#define FT_TIMEOUT_MS 20

static i2c_master_dev_handle_t s_dev;
static uint32_t s_read_errors;
static board_touch_filter_t s_filter;

static esp_err_t reg_read(uint8_t reg, uint8_t *out, size_t len) {
    return i2c_master_transmit_receive(s_dev, &reg, 1, out, len, FT_TIMEOUT_MS);
}

static esp_err_t reg_write(uint8_t reg, uint8_t value) {
    const uint8_t buf[2] = {reg, value};
    return i2c_master_transmit(s_dev, buf, sizeof(buf), FT_TIMEOUT_MS);
}

// LVGL asks for the pointer here, about 30 times a second. The controller reports glass coordinates
// (280x456); the UI is turned a quarter turn, so glass (x, y) is UI (y, PANEL_W - 1 - x).
static void read_cb(lv_indev_t *indev, lv_indev_data_t *data) {
    (void)indev;
    uint8_t r[5];  // TD_STATUS, XH, XL, YH, YL
    data->state = LV_INDEV_STATE_RELEASED;
    bool touching = false;
    if (reg_read(FT_REG_TD_STATUS, r, sizeof(r)) != ESP_OK) {
        s_read_errors++;
    } else {
        const uint8_t touches = r[0] & 0x0F;
        // The event flag is the top two bits of XH: 0 press, 1 lift, 2 contact, 3 none. Bit 6 clear means touching.
        touching = touches != 0 && touches <= 2 && (r[1] & 0x40) == 0;
    }
    if (s_filter != NULL && s_filter(touching)) return;
    if (!touching) return;
    const int gx = ((r[1] & 0x0F) << 8) | r[2];
    const int gy = ((r[3] & 0x0F) << 8) | r[4];
    int x = gy;
    int y = BOARD_PANEL_W - 1 - gx;
    if (x < 0) x = 0;
    if (x > BOARD_UI_W - 1) x = BOARD_UI_W - 1;
    if (y < 0) y = 0;
    if (y > BOARD_UI_H - 1) y = BOARD_UI_H - 1;
    data->point.x = x;
    data->point.y = y;
    data->state = LV_INDEV_STATE_PRESSED;
}

esp_err_t board_touch_start(void) {
    const i2c_master_bus_config_t bus_config = {
        .i2c_port = I2C_NUM_0,
        .sda_io_num = BOARD_TOUCH_PIN_SDA,
        .scl_io_num = BOARD_TOUCH_PIN_SCL,
        .clk_source = I2C_CLK_SRC_DEFAULT,
        .glitch_ignore_cnt = 7,
        .flags.enable_internal_pullup = true,
    };
    i2c_master_bus_handle_t bus = NULL;
    ESP_RETURN_ON_ERROR(i2c_new_master_bus(&bus_config, &bus), TAG, "i2c bus");
    ESP_RETURN_ON_ERROR(i2c_master_probe(bus, FT_ADDR, 100), TAG, "no touch controller answers at 0x%02X", FT_ADDR);
    const i2c_device_config_t dev_config = {
        .dev_addr_length = I2C_ADDR_BIT_LEN_7,
        .device_address = FT_ADDR,
        .scl_speed_hz = BOARD_TOUCH_I2C_HZ,
    };
    ESP_RETURN_ON_ERROR(i2c_master_bus_add_device(bus, &dev_config, &s_dev), TAG, "touch device");

    uint8_t chip = 0;
    uint8_t firmware = 0;
    reg_read(FT_REG_CHIP_ID, &chip, 1);
    reg_read(FT_REG_FIRMWARE_ID, &firmware, 1);
    // Normal operating mode, ESPHome's touch threshold and active report rate.
    reg_write(FT_REG_DEVICE_MODE, 0x00);
    reg_write(FT_REG_THRESHOLD, FT_THRESHOLD);
    reg_write(FT_REG_RATE_ACTIVE, FT_RATE_ACTIVE);
    ESP_LOGI(TAG, "touch controller up: chip id 0x%02X, firmware 0x%02X", chip, firmware);

    ESP_RETURN_ON_FALSE(lvgl_port_lock(1000), ESP_ERR_TIMEOUT, TAG, "lvgl lock");
    lv_indev_t *indev = lv_indev_create();
    lv_indev_set_type(indev, LV_INDEV_TYPE_POINTER);
    lv_indev_set_read_cb(indev, read_cb);
    lvgl_port_unlock();
    return ESP_OK;
}

void board_touch_set_filter(board_touch_filter_t filter) {
    s_filter = filter;
}

uint32_t board_touch_read_errors(void) {
    return s_read_errors;
}
