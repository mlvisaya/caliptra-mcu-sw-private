// Licensed under the Apache-2.0 license

use caliptra_mcu_emulator_periph::{LpcipUsbError, LpcipUsbSpeed};
use caliptra_mcu_hw_model::{InitParams, McuHwModel, ModelEmulated};
use std::sync::OnceLock;

const LIMIT: usize = 1_000_000;

fn advance(model: &mut ModelEmulated) {
    for _ in 0..1000 {
        model.step();
    }
}

fn input(model: &mut ModelEmulated, address: u8, endpoint: u8) -> Result<Vec<u8>, LpcipUsbError> {
    for _ in 0..LIMIT {
        match model.lpcip_usb_host_controller.host_in(address, endpoint) {
            Err(LpcipUsbError::Nak) => model.step(),
            result => return result,
        }
    }
    panic!("IN timeout: {}", model.output().peek());
}

fn output(model: &mut ModelEmulated, address: u8, endpoint: u8, data: &[u8]) {
    for _ in 0..LIMIT {
        match model
            .lpcip_usb_host_controller
            .host_out(address, endpoint, data)
        {
            Err(LpcipUsbError::Nak) => model.step(),
            result => {
                result.unwrap();
                return;
            }
        }
    }
    panic!("OUT timeout: {}", model.output().peek());
}

fn control_write(model: &mut ModelEmulated, setup: [u8; 8], data: &[u8]) {
    model
        .lpcip_usb_host_controller
        .host_setup(7, &setup)
        .unwrap();
    for chunk in data.chunks(64) {
        output(model, 7, 0, chunk);
    }
    assert!(input(model, 7, 0).unwrap().is_empty());
    advance(model);
}

fn control_read(model: &mut ModelEmulated, setup: [u8; 8]) -> Vec<u8> {
    let requested = usize::from(u16::from_le_bytes([setup[6], setup[7]]));
    model
        .lpcip_usb_host_controller
        .host_setup(7, &setup)
        .unwrap();
    if requested == 0 {
        assert!(input(model, 7, 0).unwrap().is_empty());
        advance(model);
        return Vec::new();
    }
    let mut data = Vec::new();
    loop {
        let packet = input(model, 7, 0).unwrap();
        let short = packet.len() < 64;
        data.extend(packet);
        if short || data.len() == requested {
            break;
        }
    }
    output(model, 7, 0, &[]);
    advance(model);
    data
}

#[test]
fn test_usb_stress_rom_bulk_control_and_halt_at_both_speeds() {
    static ROM: OnceLock<Vec<u8>> = OnceLock::new();
    let rom = ROM.get_or_init(|| super::test_rom("test-lpcip-usb-stress").unwrap());
    for (speed, packet_size) in [(LpcipUsbSpeed::Full, 64usize), (LpcipUsbSpeed::High, 512)] {
        let mut model = ModelEmulated::new_unbooted(InitParams {
            mcu_rom: rom,
            check_booted_to_runtime: false,
            ..Default::default()
        })
        .unwrap();
        model.lpcip_usb_host_controller.set_vbus(true);
        model.boot().unwrap();
        for _ in 0..LIMIT {
            if model.lpcip_usb_host_controller.connected() {
                break;
            }
            model.step();
        }
        assert!(
            model.lpcip_usb_host_controller.connected(),
            "{}",
            model.output().peek()
        );
        model.lpcip_usb_host_controller.bus_reset(speed).unwrap();
        advance(&mut model);
        model
            .lpcip_usb_host_controller
            .host_setup(0, &[0, 5, 7, 0, 0, 0, 0, 0])
            .unwrap();
        assert!(input(&mut model, 0, 0).unwrap().is_empty());
        advance(&mut model);
        control_write(&mut model, [0, 9, 1, 0, 0, 0, 0, 0], &[]);

        let caps = control_read(&mut model, [0xc0, 0x5d, 0, 0, 0, 0, 16, 0]);
        assert_eq!(&caps[..4], b"CST1");
        assert_eq!(u16::from_le_bytes([caps[8], caps[9]]), packet_size as u16);
        model
            .lpcip_usb_host_controller
            .host_setup(7, &[0x80, 6, 0, 0xff, 0, 0, 8, 0])
            .unwrap();
        assert_eq!(input(&mut model, 7, 0), Err(LpcipUsbError::Stall));
        advance(&mut model);
        assert_eq!(control_read(&mut model, [0x80, 8, 0, 0, 0, 0, 1, 0]), [1]);
        let tree = control_read(&mut model, [0x80, 6, 0, 2, 0, 0, 255, 0]);
        assert_eq!(tree.len(), 41);
        control_write(&mut model, [1, 11, 1, 0, 0, 0, 0, 0], &[]);
        assert_eq!(input(&mut model, 7, 1).unwrap(), vec![0; packet_size]);
        output(&mut model, 7, 1, &vec![0x37; packet_size]);
        advance(&mut model);

        control_write(&mut model, [0x40, 0x5e, 1, 0, 0, 0, 0, 0], &[]);
        for length in [1, 63, 64, 65, 511, 512] {
            let data: Vec<_> = (0..length).map(|i| (i * 37 + length) as u8).collect();
            for chunk in data.chunks(packet_size) {
                output(&mut model, 7, 1, chunk);
                assert_eq!(input(&mut model, 7, 1).unwrap(), chunk);
                advance(&mut model);
            }
        }

        let data: Vec<_> = (0..1024).map(|i| (i * 19) as u8).collect();
        control_write(&mut model, [0x40, 0x5b, 0, 0, 0, 0, 0, 4], &data);
        assert_eq!(
            control_read(&mut model, [0xc0, 0x5c, 0, 0, 0, 0, 0, 4]),
            data
        );
        control_write(&mut model, [0x40, 0x5b, 0, 0, 0, 0, 0, 0], &[]);
        assert!(control_read(&mut model, [0xc0, 0x5c, 0, 0, 0, 0, 0, 0]).is_empty());
        assert!(control_read(&mut model, [0xc0, 0x5c, 0, 0, 0, 0, 5, 0]).is_empty());
        control_write(&mut model, [0x40, 0x5b, 0, 0, 0, 0, 64, 0], &data[..64]);
        assert_eq!(
            control_read(&mut model, [0xc0, 0x5c, 0, 0, 0, 0, 65, 0]),
            data[..64]
        );

        control_write(&mut model, [0x40, 0x5e, 0, 0, 0, 0, 0, 0], &[]);
        control_write(&mut model, [2, 3, 0, 0, 0x81, 0, 0, 0], &[]);
        assert_eq!(input(&mut model, 7, 1), Err(LpcipUsbError::Stall));
        control_write(&mut model, [2, 1, 0, 0, 0x81, 0, 0, 0], &[]);
        assert_eq!(input(&mut model, 7, 1).unwrap(), vec![0; packet_size]);
        advance(&mut model);
        control_write(&mut model, [2, 1, 0, 0, 0x81, 0, 0, 0], &[]);
        assert_eq!(input(&mut model, 7, 1).unwrap(), vec![0; packet_size]);
        control_write(&mut model, [1, 11, 0, 0, 0, 0, 0, 0], &[]);
        assert_eq!(
            model.lpcip_usb_host_controller.host_in(7, 1),
            Err(LpcipUsbError::EndpointDisabled)
        );
    }
}
