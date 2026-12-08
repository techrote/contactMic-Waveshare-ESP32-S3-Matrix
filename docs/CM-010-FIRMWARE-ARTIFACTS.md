# CM-010 firmware build-artifact collection

Disposition: **Experimental / Draft / HOLD**. These bundles contain exact
software build products. They do not establish physical timing, native
enumeration, contact response, BLE hardware acceptance or source bandwidth.
No flashing or physical operation is performed by the collector.

## Collection after a clean build

Use the existing pinned ESP-IDF v5.5.5 environment and the separate BLE and
USB projects. Retain the entire configure/build output in a log, with shell
pipeline failure propagation enabled when using tee. Run the collector
after the build and log writer have finished:

    python tools/cm010_firmware_artifact.py --project firmware --output build/artifacts/firmware-ble --build-log build/firmware-ble.log
    python tools/cm010_firmware_artifact.py --project firmware-usb --output build/artifacts/firmware-usb --build-log build/firmware-usb.log

Each output must be a fresh directory. Collection first validates every
input, copies to a temporary sibling, verifies copied hashes, writes the
manifest and publishes the complete directory by rename. A failed copy
does not create a complete destination. Original build products remain
untouched. This is not a build command or a flash command.

The source checkout, IDF source and resolved TinyUSB checkout must be clean
for tracked files. USB still must have both Bluetooth and Wi-Fi disabled.
The resolved TinyUSB commit must match the unchanged CM-009 lock. Build
identities use the actual checked-out Git HEAD, not the pull-request merge
SHA stored in GITHUB_SHA.

## Retained contents

| Artifact content | Reason |
| --- | --- |
| Application ELF, binary and map | Exact load image, symbols and linker result |
| Bootloader ELF, binary and map | Exact companion boot image and symbols |
| Partition-table binary and every generated flash_files image | Preserve the actual offset-to-image mapping |
| project_description.json, flasher_args.json and flash_args | Preserve original generated metadata and arguments verbatim |
| sdkconfig and sdkconfig.defaults | Actual build configuration and source defaults |
| USB dependencies.lock.cmake | Source pin for the isolated USB stack |
| Complete supplied build.log | Retain compiler/configuration output for this attempt |
| manifest.json | File SHA-256/size, source and tool identities, offset mapping and HOLD status |

Build products keep their repository-relative paths within the bundle.
For example, firmware-usb/build/flasher_args.json and the referenced images
remain together under firmware-usb/build. Original generated metadata may
contain absolute build-machine paths; its bytes are preserved. The manifest
also supplies normalized artifact paths for every flash image. No argument
file is executed.

The collector accepts absolute or build-relative app_elf, app_bin and
bootloader_elf references from the ESP-IDF project description. It rejects
unavailable images, path traversal, references outside the selected build,
escaping symlinks, overlapping flash-address ranges, missing required
companions, unexpected project/target identities, dirty tracked source and
radio-enabled USB configurations. Copies must match the prevalidated bytes.

## Identity and limits

The manifest records the checkout commit/tree, tracked status, ESP-IDF
commit/version, configured and activated compiler agreement, Python and
esptool distribution versions, resolved TinyUSB identity and available
GitHub run/job/attempt metadata. Optional CM010_IDF_CONTAINER_IMAGE and
CM010_IDF_CONTAINER_DIGEST environment values are recorded as supplied;
a missing digest remains null. A versioned container tag alone does not
establish bit-for-bit reproducibility.

ESP-IDF's project_description.git_revision names the IDF version, not the
ContactMic source commit. The collector records these fields separately.
Its metadata scheme follows the official
[ESP-IDF v5.5.5 project-description template](https://github.com/espressif/esp-idf/blob/v5.5.5/tools/cmake/project_description.json.in)
and the
[project build implementation](https://github.com/espressif/esp-idf/blob/v5.5.5/tools/cmake/project.cmake).

A clean CI configure/build ties the observed checkout to these build bytes.
Collection alone cannot prove that arbitrary preexisting binaries were
compiled from the current source. A subsequent operator run must verify
the runtime firmware revision and actual ELF hash independently. Never
substitute a historical physical ELF hash, and never treat a successful
compile or artifact upload as the 600-second MEDIUM timing gate.

The independent fixture tests create no firmware or hardware evidence:

    python -I -m unittest discover -s tests/tooling -p test_cm010_firmware_artifact.py -v

They verify known file bytes and SHA-256 values, offsets, malformed/missing
inputs, path containment, source mutation, USB-radio rejection and failure
before publication. Real firmware jobs separately qualify collection
against the exact ESP-IDF build outputs.
