// Licensed under the Apache-2.0 license

#[cfg(feature = "test-lpcip-usb-enumeration")]
pub fn enumeration_test() -> ! {
    caliptra_mcu_usb_common::enumeration_test(test_parameters())
}

#[cfg(feature = "test-lpcip-usb-stress")]
pub fn stress_test() -> ! {
    let mut params = test_parameters();
    params.enable_logs = false;
    #[cfg(feature = "test-lpcip-usb-stress-mcu1")]
    {
        use tock_registers::interfaces::Readable;
        // MCU0 owns the only PHY/hub. Do not initialize DEV1 until it connects the hub.
        let shared: caliptra_mcu_romtime::StaticRef<
            caliptra_mcu_registers_generated::usb_combo::regs::UsbCombo,
        > = unsafe { caliptra_mcu_romtime::StaticRef::new(FPGA_USB_COMBO_ADDR as *const _) };
        let start = caliptra_mcu_romtime::mcycle();
        use caliptra_mcu_registers_generated::usb_combo::bits::Control;
        let ready = Control::Enable::SET.value | Control::Dcon::SET.value;
        while shared.hub_control.get() & ready != ready {
            if caliptra_mcu_romtime::mcycle().wrapping_sub(start) > 3_600_000_000 {
                caliptra_mcu_romtime::println!("[mcu1-usb-stress] MCU0 hub readiness timed out");
                caliptra_mcu_romtime::test_exit(1);
            }
            core::hint::spin_loop();
        }
        caliptra_mcu_romtime::println!("[mcu1-usb-stress] Starting DEV1, PID 0008");
    }
    caliptra_mcu_usb_common::stress_test(params)
}

pub const FPGA_USB_COMBO_ADDR: usize = 0xa420_0000;
pub const FPGA_USB_DEV0_MEM_ADDR: usize = 0xa430_0000;

pub fn test_parameters() -> caliptra_mcu_usb_common::UsbParams {
    use caliptra_mcu_romtime::StaticRef;
    use caliptra_mcu_usb_common::UsbParams;

    // VCK190 maps the USB blocks through AXI at these platform addresses, not
    // the subsystem-local addresses in the generated register definitions.
    // The board/gateware must release external USB3320 reset and supply its
    // reference/ULPI and CSR/SRAM clocks before entering this test. No PHY
    // reset GPIO is assumed here. Failed startup is reported by the driver.
    // Placeholder identity/power values are gated test policy, not release IDs
    // or an approved board VBUS budget. Hardware services hub requests; Device 0
    // is port 1 and Device 1 stays disabled at reset.
    UsbParams {
        shared_phy_owner: !cfg!(feature = "test-lpcip-usb-stress-mcu1"),
        // The DEV1 window has the identical device-CSR layout at offset zero.
        // Secondary mode must never access the shared fields beyond that CSR block.
        registers: unsafe {
            StaticRef::new(if cfg!(feature = "test-lpcip-usb-stress-mcu1") {
                0xa440_0000
            } else {
                FPGA_USB_COMBO_ADDR
            } as *const _)
        },
        packet_memory: unsafe {
            StaticRef::new(if cfg!(feature = "test-lpcip-usb-stress-mcu1") {
                0xa450_0000
            } else {
                FPGA_USB_DEV0_MEM_ADDR
            } as *const _)
        },
        vendor_id: 0x0424,
        product_id: if cfg!(feature = "test-lpcip-usb-stress-mcu1") {
            0x0008
        } else {
            0x0007
        },
        device_revision: 0x0100,
        self_powered: true,
        max_power_2ma: 0,
        remote_wakeup: false,
        force_full_speed: false,
        enable_hub: !cfg!(feature = "test-lpcip-usb-stress-mcu1"),
        enable_logs: true,
        poll_limit: 1_000_000,
    }
}
