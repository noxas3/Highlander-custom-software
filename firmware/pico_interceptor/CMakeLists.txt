# Build the Pico firmware.
#
#   export PICO_SDK_PATH=~/pico-sdk          # where the Pico SDK is cloned
#   mkdir build && cd build
#   cmake .. -DPICO_BOARD=pico               # or pico2 for a Pico 2
#   make -j4
#
# Then hold BOOTSEL on the Pico, plug it in, and copy
# build/hamish_interceptor.uf2 onto the drive that appears.

cmake_minimum_required(VERSION 3.13)

# Must come before project(): pulls in the Pico SDK
include(pico_sdk_import.cmake)

project(hamish_interceptor C CXX ASM)
set(CMAKE_C_STANDARD 11)
pico_sdk_init()

add_executable(hamish_interceptor
    src/main.c
    src/lin_bus.c
    src/lin_frame.c
    src/host_proto.c
    src/climate_map.c
    src/power_logic.c
    src/sensors.c
    src/trailer.c        # trailer light check: off / on / flashing
    src/swc.c            # steering-wheel buttons: report settled readings
    src/sleep.c          # deep sleep while parked
)

target_link_libraries(hamish_interceptor
    pico_stdlib          # basics: GPIO, timers, stdio
    pico_multicore       # second core for the panel-side LIN
    hardware_uart
    hardware_i2c
    hardware_adc
    hardware_pwm         # times the dash dimmer signal
    hardware_watchdog
    hardware_sync
    hardware_clocks      # deep sleep: switch clocks to the crystal
    hardware_pll
    hardware_xosc
)

# The Pi talks to us over USB serial, not the UART pins (those are LIN)
pico_enable_stdio_usb(hamish_interceptor 1)
pico_enable_stdio_uart(hamish_interceptor 0)

# If the Pi stops reading its USB port (frozen program), printf waits this
# long before giving up. The SDK's default is 0.5 s, the same as our hardware
# watchdog (WATCHDOG_MS), so a frozen Pi would keep resetting the Pico, which
# then never got as far as power-cycling the Pi.
target_compile_definitions(hamish_interceptor PRIVATE PICO_STDIO_USB_STDOUT_TIMEOUT_US=100000)

# Produce the .uf2 file for drag-and-drop flashing
pico_add_extra_outputs(hamish_interceptor)

# Turn on compiler warnings for our own code
target_compile_options(hamish_interceptor PRIVATE -Wall -Wextra -Wno-unused-parameter)

# On-screen climate control is set aside for now. To build the full climate
# interceptor later:  cmake .. -DHAMISH_ENABLE_CLIMATE=ON
# (The trailer light check uses two of the same pins, so config.h leaves it
# out of a climate build automatically.)
option(HAMISH_ENABLE_CLIMATE "Build the climate LIN interceptor" OFF)
if(HAMISH_ENABLE_CLIMATE)
    target_compile_definitions(hamish_interceptor PRIVATE ENABLE_CLIMATE=1)
endif()
