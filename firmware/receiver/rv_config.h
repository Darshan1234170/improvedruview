/*
 * rv_config.h — RuView-NextLevel receiver : ALL TUNABLES IN ONE PLACE
 * -------------------------------------------------------------------
 * Adapted from PlugAndPlay-RuView with two changes:
 *
 *   1. Every define is wrapped in #ifndef, so platformio.ini can override
 *      per-node values (-DRV_NODE_ID=2) and ONE source tree builds all
 *      three receivers. Edit the defaults here ONCE (WiFi + host IP +
 *      illuminator MAC); only the node id differs between boards.
 *
 *   2. Defaults follow docs/ARCHITECTURE.md: dedicated ESP-NOW illuminator
 *      (RV_TRAFFIC_SOURCE 0), HT20 everywhere (RV_USE_HT40 0), channel 6.
 *
 * Target: ESP32-S3 (N16R8 or any S3). Arduino-ESP32 core 3.x.
 */

#pragma once

// ============================================================================
// 1. IDENTITY & NETWORK  — EDIT THESE
// ============================================================================

// Unique id, 1..254. Set per node by platformio.ini (env:rx1/rx2/rx3);
// this default only applies if you build without an override.
#ifndef RV_NODE_ID
#define RV_NODE_ID              1
#endif

// The DIR-825's 2.4 GHz test SSID (see docs/ROUTER-DIR825.md).
#ifndef RV_WIFI_SSID
#define RV_WIFI_SSID            "G. Nepal"       /* personal 2.4 GHz net  */
#endif
#ifndef RV_WIFI_PASS
#define RV_WIFI_PASS            "fatbuddha"      /* its WPA/WPA2 passphrase */
#endif

// The laptop running host/run.py (give it a static lease on the router).
#ifndef RV_HOST_IP
#define RV_HOST_IP              "192.168.1.75"   /* laptop on G. Nepal LAN */
#endif
#ifndef RV_HOST_PORT
#define RV_HOST_PORT            5566
#endif

// ============================================================================
// 2. THE ILLUMINATOR
// ============================================================================
//
//    0 = DEDICATED ESP32 ILLUMINATOR  (firmware/bridge_illum — the default
//        for this rig: deterministic 100 Hz, pinned MCS0 HT20, and all
//        three receivers hear the SAME frame -> seq-join alignment)
//    1 = THE ROUTER (fallback): receivers ping the gateway at a fixed
//        cadence and every echo reply carries a channel estimate. 50-90 Hz,
//        RTT-jittered. Use if the bridge board is unavailable.
#ifndef RV_TRAFFIC_SOURCE
#define RV_TRAFFIC_SOURCE       0
#endif

#ifndef RV_PING_INTERVAL_MS
#define RV_PING_INTERVAL_MS     10
#endif

// The transmitter MAC to lock onto.
//   RV_TRAFFIC_SOURCE 0 : bridge_illum prints this line at boot — paste it.
//   RV_TRAFFIC_SOURCE 1 : leave all-zero; the firmware fills in the BSSID.
#ifndef RV_ILLUMINATOR_MAC
/* MAC printed by bridge_illum at boot (the spare ESP32's STA MAC). */
#define RV_ILLUMINATOR_MAC      { 0x30, 0x76, 0xF5, 0xE6, 0x4F, 0xD4 }
#endif

// Set 0 during first bring-up to accept CSI from ANY transmitter.
#ifndef RV_LOCK_TO_ILLUMINATOR
#define RV_LOCK_TO_ILLUMINATOR  1
#endif

#ifndef RV_LOCK_FRAME_LENGTH
#define RV_LOCK_FRAME_LENGTH    1
#endif
#ifndef RV_RELOCK_AFTER
#define RV_RELOCK_AFTER         400
#endif

// Must match the router AND the illuminator. Channel 6 per the network plan.
#ifndef RV_CHANNEL
#define RV_CHANNEL              11    /* G. Nepal 2.4 GHz is on ch 11 */
#endif

// ============================================================================
// 3. CSI ACQUISITION  — HT20 by design (docs/ARCHITECTURE.md §0)
// ============================================================================
//
// HT40 was measured to degrade silently under 20/40 coexistence, and the
// ESP-NOW illuminator pins HT20 MCS0 anyway: one fixed 52-bin layout keeps
// the whole pipeline single-mode. Do not turn this on casually.
#ifndef RV_USE_HT40
#define RV_USE_HT40             0
#endif

#ifndef RV_USE_LTF
#define RV_USE_LTF              1        /* HT-LTF (56 tones) */
#endif
#ifndef RV_INCLUDE_PILOTS
#define RV_INCLUDE_PILOTS       0
#endif
#ifndef RV_LTF_MERGE
#define RV_LTF_MERGE            false    /* keep L-LTF / HT-LTF separate */
#endif
#ifndef RV_CHANNEL_FILTER
#define RV_CHANNEL_FILTER       false    /* keep subcarriers independent  */
#endif

// ============================================================================
// 4. PRESENCE DETECTION  (WiDetect — on-device; the host runs its own)
// ============================================================================

#ifndef RV_ACF_WINDOW
#define RV_ACF_WINDOW           128
#endif
#ifndef RV_PFA_Z
#define RV_PFA_Z                3.0902f  /* Pfa = 1e-3 */
#endif
#ifndef RV_HYST_RATIO
#define RV_HYST_RATIO           0.60f
#endif
#ifndef RV_CLEAR_FRAMES
#define RV_CLEAR_FRAMES         25
#endif

// ============================================================================
// 5. STREAMING
// ============================================================================

#ifndef RV_SEND_DECIMATION
#define RV_SEND_DECIMATION      1
#endif
#ifndef RV_SEND_RAW_IQ
#define RV_SEND_RAW_IQ          1
#endif
#ifndef RV_HEALTH_INTERVAL_MS
#define RV_HEALTH_INTERVAL_MS   2000
#endif

// ============================================================================
// 6. DEBUG
// ============================================================================

#ifndef RV_SERIAL_BAUD
#define RV_SERIAL_BAUD          115200
#endif
#ifndef RV_PRINT_EVERY
#define RV_PRINT_EVERY          100
#endif
#ifndef RV_BOOT_SELFTEST
#define RV_BOOT_SELFTEST        1
#endif
