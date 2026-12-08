// Crash records over USB (contracts/hb1/README.md, "Crash records"): the core dump the display wrote at its last crash,
// sent to the host on T=CORE OP=GET and forgotten on OP=ERASE.
#pragma once

#include <stdbool.h>

#ifdef __cplusplus
extern "C" {
#endif

// Checks once whether a record is kept (for DEV's CORE). Call before the link starts.
void core_tx_init(void);

// A T=CORE line from the host (the link's receive task).
void core_tx_handle(const char *line);

// A checked record is kept.
bool core_tx_present(void);

#ifdef __cplusplus
}
#endif
