# I3C and AXI Streaming Boot

These diagrams follow image transfer and failure handling after MCU ROM submits
`RI_DOWNLOAD_FIRMWARE`, in the same flowchart style as the
[USB recovery flow](https://github.com/mlvisaya/caliptra-mcu-sw-private/blob/mlvisaya/usb-recovery-emulator/docs/src/usb_recovery_emulation.md#initialization-and-cooperative-service-loop).
They describe the current reference implementation, not a proposed recovery
policy.

Prerequisites are condensed: MCU ROM has selected and initialized the active
I3C recovery interface, provisioned Caliptra's non-secret fuses, configured
access permissions and watchdogs, and installed the owner public key hash.
See [Cold Boot Flow](./rom.md#cold-boot-flow) for those steps.
The diagrams cover ordinary, unencrypted cold boot; encrypted boot has a
separate decryption/activation tail.

## Ownership and image order

Both transports use the same recovery registers and Caliptra DMA consumer.
The difference is **who supplies the bytes and sends activation**:

| Responsibility | I3C streaming boot | AXI streaming boot from flash |
|---|---|---|
| Recovery agent / producer | External BMC over I3C | MCU ROM's image-provider state machine |
| Recovery hardware mode | I3C mode; `REC_INTF_BYPASS = 0` | AXI bypass; `REC_INTF_BYPASS = 1` |
| Payload input | OCP `INDIRECT_FIFO_DATA` writes over I3C | MCU AXI writes to `TTI TX_DATA_PORT`, routed to the indirect FIFO |
| Payload consumer and image authentication | Caliptra ROM, then Caliptra Runtime | Same |
| MCU ROM while streaming | Wait for MCU firmware ready, checking Caliptra fatal/ECC errors | Read flash, feed FIFO, and perform activation handshake; then wait for MCU firmware ready |

Caliptra requests the following recovery image indices in order. These indices
are not flash image identifiers.

| Index | Image | Consumer and destination |
|---|---|---|
| 0 | Caliptra FMC + Runtime bundle | Caliptra ROM downloads to MCU SRAM as staging, authenticates the bundle, and loads Caliptra firmware |
| 1 | SoC authorization manifest | Caliptra Runtime downloads into Caliptra memory and validates/installs the manifest |
| 2 | MCU Runtime | Caliptra Runtime downloads to MCU SRAM, hashes it, and authorizes/stashes its measurement against the SoC manifest |

**Three different milestones must not be conflated:**

1. Payload transferred: bytes have arrived; this does not authenticate them.
2. `BOOTING_IMAGE`: Caliptra has received the activation command and is about
   to process the image; this is also not authentication success.
3. MCU firmware ready: Caliptra has authorized the MCU image and published
   `SS_GENERIC_FW_EXEC_CTRL[0][2]`. Only then may MCU ROM finish its boot checks.

## I3C streaming boot

The I3C recovery hardware handles the wire protocol and FIFO. MCU ROM does not
run a per-packet I3C service loop, copy payloads, or issue image activation.
The BMC and Caliptra drive the image handshake while MCU ROM polls readiness.

```mermaid
flowchart TD
    Start(["Streaming boot entry"])
    RI["MCU ROM: submit RI_DOWNLOAD_FIRMWARE<br/>Caliptra ROM acknowledges command before transfer"]
    RIOK{"Mailbox submission and completion successful?"}
    MFail["MCU ROM: fatal-error handler<br/>Do not boot MCU Runtime"]
    MWait{"MCU ROM: firmware-ready bit set?"}
    MErr{"Caliptra firmware fatal error<br/>or ICCM/DCCM uncorrectable ECC?"}
    Tail["MCU ROM: finish header/load checks<br/>Wait for Caliptra runtime mailbox readiness<br/>Finish measurements and recovery cleanup"]
    Reset["MCU ROM: request MCU reset<br/>Firmware Boot flow jumps to MCU Runtime"]

    subgraph Stream["BMC + I3C recovery hardware + Caliptra"]
        Request["Caliptra: request image index 0, then 1, then 2<br/>DEVICE_STATUS = Recovery mode<br/>RECOVERY_STATUS = Awaiting image + index"]
        Supply["BMC: observe requested index<br/>Program FIFO controls and image length in DWORDs<br/>Send image through INDIRECT_FIFO_DATA"]
        Wire{"Recovery transaction accepted by hardware?"}
        WireErr["Hardware: record enabled transport errors<br/>Drain/discard errored transaction<br/>BMC must diagnose and decide how to recover"]
        DMA["Caliptra DMA: consume indirect FIFO<br/>Wait for payload_available as data arrives"]
        Pending["Caliptra: all declared bytes downloaded<br/>DEVICE_STATUS = Recovery pending"]
        Activate["BMC: observe pending status<br/>Write RECOVERY_CTRL.ACTIVATE_REC_IMG = 0xF"]
        Booting["Caliptra: observe activation<br/>RECOVERY_STATUS = Booting image"]
        Auth{"Caliptra: authenticate / authorize image"}
        CFail["Caliptra: publish authentication error<br/>and boot-failure reason; enter fatal handling"]
        Last{"Image index 2?"}
        Next["Caliptra: clear activation / reset FIFO<br/>Proceed to next image"]
        Ready["Caliptra Runtime: publish MCU firmware ready<br/>Request MCU reset through MCI"]
        Stall["Missing bytes, no activation, or agent stops:<br/>consumer waits; no local transfer deadline<br/>Watchdog / host timeout governs escalation"]
    end

    Start --> RI --> RIOK
    RIOK -->|No| MFail
    RIOK -->|Yes| MWait
    RIOK -->|Yes| Request
    MWait -->|No| MErr
    MErr -->|No| MWait
    MErr -->|Yes| MFail
    MWait -->|Yes| Tail --> Reset
    Request --> Supply --> Wire
    Wire -->|Yes| DMA --> Pending --> Activate --> Booting --> Auth
    Wire -->|No| WireErr
    WireErr -.-> Stall
    DMA -.->|Bytes stop arriving| Stall
    Pending -.->|Activation never arrives| Stall
    Auth -->|Failure| CFail
    CFail -.-> MErr
    Auth -->|Success| Last
    Last -->|No| Next --> Request
    Last -->|Yes| Ready
    Ready -.-> MWait
```

### Transfer and error observations

| Step | Register / signal | Owner and meaning |
|---|---|---|
| Request next image | `PROT_CAP_2`, `DEVICE_STATUS_0`, `RECOVERY_STATUS` | Caliptra publishes capabilities, recovery mode (`0x3`), and awaiting image (`0x1`) with the requested index. |
| Supply payload | `INDIRECT_FIFO_CTRL_0/1`, `INDIRECT_FIFO_DATA` | BMC configures the transfer, declares the image size in DWORDs, and writes FIFO data. Caliptra DMA reads the FIFO over AXI; it does not read flash directly. |
| Apply backpressure | FIFO status and `payload_available` | BMC must respect FIFO capacity. Caliptra DMA waits for available blocks. A short/incomplete image can leave it waiting. |
| Activate | `DEVICE_STATUS_0`, `RECOVERY_CTRL` | After DMA finishes, Caliptra publishes recovery pending (`0x4`) and waits for BMC activation (`0xF`). |
| Begin processing | `RECOVERY_STATUS` | Caliptra publishes booting image (`0x2`) before authentication/authorization completes. |
| Detect malformed traffic | TTI `TARGET_ERR_CTRL`, `TARGET_ERR_INTR_STATUS`, `TARGET_ERR_CNT_RI_*` | RTL detects PEC/parity, length, read-only/unsupported-command and overflow conditions, subject to the applicable detection enables. Interrupt enables separately control IRQ delivery. MCU ROM's firmware-ready loop does not service these TTI errors. |

Status-decoding detail: at the pinned Caliptra revision,
`download_image_to_caliptra` publishes booting status with index **0**, even
when downloading the SoC manifest requested as index 1. Diagnose the phase from
the preceding request as well as the current status; do not infer a new bundle
request from that booting-status index alone.

An I3C transaction ending with STOP is normal; it is not equivalent to a USB
disconnect or an aborted image. A premature STOP within a command can be a
length error. The RTL receiver can drain an errored transaction and return to
idle, but that **does not establish that the image, FIFO position, or Caliptra
DMA can be safely resumed**. There is no MCU ROM whole-image retry path in
ordinary I3C boot. Do not copy the USB reset/disconnect policy onto this path.

## AXI streaming boot from flash

This path requires AXI-bypass support (`hw-2-1`) and a configured
`ImageProviderManager`. MCU ROM selects it when generic input wire 1 bit 29 or
`request_recovery_boot` requests recovery boot. The flash provider maps each
requested recovery index to its flash entry and reads that entry's payload.

```mermaid
flowchart TD
    Start(["Flash streaming boot entry"])
    Config{"AXI bypass supported and<br/>image-provider manager configured?"}
    ConfigFail["MCU ROM: fatal<br/>RECOVERY_NOT_CONFIGURED"]
    RI["MCU ROM: submit RI_DOWNLOAD_FIRMWARE<br/>Wait for mailbox acknowledgement"]
    RIOK{"Mailbox submission and completion successful?"}
    MFail["MCU ROM: fatal-error handler<br/>Do not boot MCU Runtime"]
    Bypass["MCU ROM: set REC_INTF_CFG.REC_INTF_BYPASS = 1<br/>Select provider according to manager policy"]

    subgraph Pump["MCU ROM: load_image_to_recovery"]
        Caps["Read PROT_CAP_2 and DEVICE_STATUS_0<br/>Wait for supported device-status / recovery state"]
        Request["Wait for RECOVERY_STATUS = Awaiting image<br/>Read requested image index"]
        Flash["Clear REC_PAYLOAD_DONE<br/>FlashImageProvider: validate V3 header/table/entry<br/>Locate requested image and declare length in DWORDs"]
        ReadOK{"Provider ready / read successful?"}
        Retry["Return provider error to manager<br/>Apply Continue / Retry / RetryForever policy"]
        More{"Provider available under policy?"}
        Empty{"INDIRECT_FIFO_STATUS_0.EMPTY?"}
        Write["Read next flash block<br/>Write 64 DWORDs through TTI TX_DATA_PORT"]
        Sent{"Declared image bytes supplied?"}
        Done["Set REC_PAYLOAD_DONE = 1<br/>Wait for DEVICE_STATUS = Recovery pending"]
        Activate["Write REC_INTF_REG_W1C_ACCESS<br/>RECOVERY_CTRL_ACTIVATE_REC_IMG = 0xF"]
        Advance{"Caliptra status after activation"}
        PumpDone["Exit image-provider pump<br/>Record successful provider boot type"]
        Stall["Unexpected / error status, FIFO not drained,<br/>or no pending / activation progress:<br/>keep polling; no local deadline or fatal-error poll"]
    end

    subgraph Consumer["Caliptra ROM, then Caliptra Runtime"]
        Core["Request indices 0, 1, 2 in order<br/>DMA indirect FIFO to destination<br/>Publish Recovery pending and wait for activation"]
        Auth{"Publish Booting image<br/>Authenticate / authorize image"}
        CFail["Publish authentication error and boot failure<br/>Enter fatal handling"]
        Next["After index 0 or 1 succeeds:<br/>clear activation / reset FIFO<br/>Request next image"]
        Ready["After index 2 succeeds:<br/>publish MCU firmware ready and request MCU reset"]
    end

    Wait{"MCU firmware-ready bit set?"}
    Err{"Caliptra firmware fatal error<br/>or ICCM/DCCM uncorrectable ECC?"}
    Tail["Finish MCU boot checks, measurements and cleanup<br/>Request MCU reset; Firmware Boot jumps to Runtime"]

    Start --> Config
    Config -->|No| ConfigFail
    Config -->|Yes| RI --> RIOK
    RIOK -->|No| MFail
    RIOK -->|Yes| Bypass --> Caps --> Request --> Flash --> ReadOK
    RIOK -->|Yes| Core
    ReadOK -->|No| Retry --> More
    More -->|Yes| Caps
    More -->|No: providers exhausted| MFail
    ReadOK -->|Yes| Empty
    Empty -->|No| Empty
    Empty -->|Yes| Write
    Write -->|Provider read error| Retry
    Write -->|Read and write completed| Sent
    Sent -->|No| Empty
    Sent -->|Yes| Done --> Activate --> Advance
    Core -.-> Done
    Activate -.-> Auth
    Auth -->|Failure| CFail
    Auth -->|Index 0 or 1 succeeds| Next
    Next -.-> Request
    Auth -->|Index 2 succeeds| Ready
    Advance -->|DEVICE_STATUS = Recovery mode| Request
    Advance -->|RECOVERY_STATUS = Booting image, index 2| PumpDone
    Advance -->|Otherwise: continue polling| Stall
    CFail -.-> Stall
    Stall -.-> Advance
    PumpDone --> Wait
    Wait -->|No| Err
    Err -->|No| Wait
    Err -->|Yes| MFail
    Ready -.-> Wait
    Wait -->|Yes| Tail
```

### Transfer and error observations

| Step | Register / state | Implemented behavior |
|---|---|---|
| Select bypass | `REC_INTF_CFG.REC_INTF_BYPASS` | MCU sets it once before running the provider manager. The I3C wire-protocol path is bypassed; bytes come from MCU AXI writes. |
| Resolve image | `FlashImageProvider::image_ready(index)` | Maps indices 0/1/2 to Caliptra bundle / SoC manifest / MCU Runtime. Rejects invalid V3 headers, invalid entry checksums, out-of-partition tables/payloads, overlapping table/payload ranges, missing images, unsupported indices and storage read errors. These checks do not replace Caliptra image authentication. |
| Declare transfer | `REC_INTF_CFG.REC_PAYLOAD_DONE = 0`; `INDIRECT_FIFO_CTRL_1` | Clear the previous payload-done indication before preparing the next image; program length as `image_size / 4`. |
| Feed FIFO | `INDIRECT_FIFO_STATUS_0.EMPTY`; `TTI TX_DATA_PORT` | Wait for FIFO empty, then read a zero-initialized 256-byte buffer and write 64 DWORDs. The current pump writes a full buffer even for the final partial block; the declared image length governs Caliptra consumption. |
| Finish supply | `REC_INTF_CFG.REC_PAYLOAD_DONE = 1` | Producer has supplied the declared bytes. This is not a consumer/authentication success indication. |
| Activate | `REC_INTF_REG_W1C_ACCESS.RECOVERY_CTRL_ACTIVATE_REC_IMG` | After recovery pending, MCU supplies activation `0xF` through the bypass W1C-access register, not through an I3C transaction. |
| Select next image | `DEVICE_STATUS_0`, then `RECOVERY_STATUS` | After activation, MCU first requires recovery mode before advancing to the next request, avoiding a stale awaiting-image value. It exits on booting image index 2 (or device healthy), not on MCU authorization success. |
| Retry provider | `ImageProviderManager` | Only a returned provider error invokes provider retry/fallback. The manager re-enters the loader; it does not reset Caliptra, undo consumed bytes, or guarantee a safe whole-image restart. |

**Important error-handling asymmetry:** while inside the provider pump, MCU ROM
does not call `wait_for_firmware_ready`, poll Caliptra fatal/ECC errors, or
convert recovery error status into a returned error. It can therefore remain
in a status/FIFO wait after Caliptra has failed. If the pump has already exited
on booting image 2, the subsequent firmware-ready loop does check Caliptra
fatal/ECC errors. A provider returning `Ok` for all reads does not imply the
boot attempt will complete.

## Error cases during streaming

The table distinguishes an explicit error path from an unbounded wait.
Watchdog configuration and platform fatal handlers determine the ultimate
reset/halt behavior; there is no universal automatic streaming restart.

| Failure point | Detection / observable result | I3C behavior | AXI/flash behavior |
|---|---|---|---|
| `RI_DOWNLOAD_FIRMWARE` submission or completion fails | MCU mailbox API returns error | MCU fatal: `ROM_COLD_BOOT_START_RI_DOWNLOAD_ERROR` or `ROM_COLD_BOOT_FINISH_RI_DOWNLOAD_ERROR` | Same; provider pump has not started. |
| BMC transaction has bad PEC/parity, malformed length, unsupported command or illegal write | RTL recovery receiver error; applicable TTI status/counter | Hardware drains/discards the errored transaction. MCU readiness polling does not implement BMC retransmission or FIFO resynchronization. | I3C wire errors do not apply to bypass writes. AXI/storage failures are separate. |
| BMC/producer overruns FIFO | RTL overflow detection/status, where enabled; possible lost data | Agent must diagnose FIFO/transport state; do not assume transparent retry. | Pump waits for FIFO empty before each block; no returned provider error is generated merely because status stops progressing. |
| Flash header/table/image missing, invalid or unreadable | `image_ready` or `next_bytes` returns `Err(())` | Not applicable. | Manager applies configured provider policy. Exhaustion becomes `ROM_COLD_BOOT_LOAD_IMAGE_ERROR`. |
| Producer stops mid-image, wrong declared length, FIFO never ready, or activation never sent | Payload, FIFO, or activation wait does not complete | Caliptra/BMC can wait indefinitely at this layer. | MCU pump/Caliptra can wait indefinitely at this layer; manager policy is not entered without a returned error. |
| Caliptra DMA/AXI transaction fails | DMA error status / interrupt details; completion may stall | DMA helper is documented to block on DMA error; no generic recoverable transfer error is returned by that wait. | Same consumer behavior; MCU may also remain blocked waiting for FIFO/status progress. |
| Index 0 Caliptra bundle fails verification (key/signature/digest/layout/SVN, etc.) | Caliptra publishes recovery authentication error `0xD`, failed index 0, device boot failure `0xE`, and mapped reason | MCU readiness loop detects the resulting Caliptra fatal error. | Pump has no transition for these failure statuses; it can keep polling until external/watchdog escalation. |
| Index 1 SoC manifest fails validation | Same recovery/device failure indications, failed index 1 and mapped manifest reason; Runtime reset flow returns error to fatal handling | MCU readiness loop detects Caliptra fatal error. | Same pump limitation as index 0. No automatic fallback on authentication failure. |
| Index 2 MCU digest is not authorized, or authorization errors | Same failure indications, failed index 2; main-firmware authentication-failure reason `0xC` | MCU must not boot; readiness loop detects Caliptra fatal error. | If pump already exited on booting index 2, readiness loop detects fatal error; otherwise it can remain in the pump. |
| Caliptra firmware fatal or ICCM/DCCM uncorrectable ECC while MCU waits for ready | `CPTRA_FW_ERROR_FATAL`, `CPTRA_HW_ERROR_FATAL` | MCU enters fatal handler. | Same **after** provider pump returns; not a per-iteration check inside the pump. |
| MCU final header/load check fails after ready | Configured header verifier rejects, or loaded entry word is zero | MCU fatal; no jump to Runtime. | Same. |
| Bus interruption, controller reset, MCU reset or Caliptra reset during transfer | Scope depends on which state/FIFOs/registers were reset | No common transparent resume policy is implemented by MCU ROM. | Provider retry is not reset coordination; do not assume producer and consumer remain synchronized. |

For diagnosis, capture the **current image index and phase**, recovery and FIFO
status, Caliptra firmware/hardware error registers, MCU MCI fatal status, and
the latest boot checkpoint before resetting. For I3C also capture TTI recovery
error status/counters; for flash capture the active provider and failing
header/read operation. A watchdog timeout is evidence of missing progress,
not by itself proof of a transport or authentication failure.

## Implementation references

MCU-side sources:

- [Cold boot entry, mailbox request, provider pump selection and common tail](../../rom/src/cold_boot.rs)
- [Provider manager, streaming state machine and activation handshake](../../rom/src/recovery.rs)
- [Flash image provider and recovery-index mapping](../../rom/src/recovery/flash.rs)
- [Firmware-ready and fatal/ECC polling](../../rom/src/rom.rs)
- [Firmware Boot reset and jump](../../rom/src/fw_boot.rs)
- [I3C recovery receiver, malformed-command handling and error drain](../../hw/caliptra-ss/third_party/i3c-core/src/recovery/recovery_receiver.sv)
- [TTI recovery error status and counters](../../hw/caliptra-ss/third_party/i3c-core/src/hci/tti.sv)
- [AXI bypass hardware architecture](../../hw/caliptra-ss/docs/CaliptraSSHardwareSpecification.md#axi-streaming-boot-recovery-interface)

Caliptra-side references use the revision pinned by this workspace's
[Cargo manifest](../../Cargo.toml):

- [ROM command acknowledgement, bundle download and verification](https://github.com/chipsalliance/caliptra-sw/blob/e5d1f27b15ba02e4e0a57b942bbde39b74cab2eb/rom/dev/src/flow/cold_reset/fw_processor/mod.rs)
- [DMA image request, pending/activation handshake and recovery error codes](https://github.com/chipsalliance/caliptra-sw/blob/e5d1f27b15ba02e4e0a57b942bbde39b74cab2eb/drivers/src/dma.rs)
- [Runtime manifest/MCU recovery flow and authentication failure reporting](https://github.com/chipsalliance/caliptra-sw/blob/e5d1f27b15ba02e4e0a57b942bbde39b74cab2eb/runtime/src/recovery_flow.rs)
- [Runtime reset-flow fatal handling](https://github.com/chipsalliance/caliptra-sw/blob/e5d1f27b15ba02e4e0a57b942bbde39b74cab2eb/runtime/src/main.rs)
