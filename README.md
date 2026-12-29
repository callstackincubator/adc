# ADC

Use Cloud Devices from your terminal, GitHub Actions, or an MCP client.

## Homebrew

```sh
brew tap margelo/adc https://github.com/callstackincubator/adc.git
brew install margelo/adc/adc
```

For Android connections, install Android Platform Tools if `adb` is missing.

```sh
brew install --cask android-platform-tools
```

Run `adc login` for a Platform-connected workspace, or set `ADC_API_KEY` to a Cloud Devices API key. Use `adc run` to acquire a device, run a command with `ANDROID_SERIAL` set, and release the device when the command finishes.

```sh
adc run --name smoke -- adb shell getprop sys.boot_completed
```

Use `adc connect LEASE_ID` to keep a leased device attached between commands. After a network problem it comes back with the same serial. Commands that were running then fail, and `adb forward` and `adb reverse` rules have to be set again. The connection closes when the lease ends or after an hour without network.

Use `adc device-options` to list available form factors, Android API levels, display limits, and defaults. `adc provision` and `adc run` accept `--form-factor`, `--api-level`, `--width`, `--height`, and `--dpi`.

```sh
adc device-options
adc provision --form-factor tv --wait
adc run --name layout --api-level 35 --width 1080 --height 1920 --dpi 400 -- adb shell wm size
```

A standard Android lease can use either CPU architecture by default. Pass `--architecture arm64` or `--architecture amd64` when the app only ships native code for one CPU architecture. The lease then waits for a device on a matching server and never starts on another one.

```sh
adc run --name perf --architecture arm64 -- adb shell getprop ro.product.cpu.abi
```

### OpenHarmony and Huawei HarmonyOS NEXT phones

Use ADC 0.7.1 or later for Huawei HarmonyOS NEXT. If `adc device-options` lists `harmonyos_next`, select the Huawei ARM64 6.0 image with `--platform harmonyos --api-level 22`. Use `api-level: '22'` in the action or `api_level: 22` in MCP. This image runs HAPs over HDC with loopback-only networking. Network services, accounts and hardware capabilities are outside its scope.

```sh
adc run --platform harmonyos --api-level 22 -- sh -c 'hdc -t "$HDC_TARGET" shell param get const.product.software.version'
```


If `adc device-options` lists `openharmony`, put the OpenHarmony SDK's `hdc` tool on PATH. Select `--platform harmonyos` to book a fresh OpenHarmony 7.0 phone (API 26, ARM64, 720 × 1600 at 320 dpi) at the standard rate. Android remains the default.

```sh
adc run --platform harmonyos -- sh -c 'hdc -t "$HDC_TARGET" shell param get const.ohos.fullname'
adc provision --platform harmonyos --wait
adc connect LEASE_ID
hdc -t SERIAL install app.hap
adc disconnect LEASE_ID
adc release LEASE_ID
```

Use the serial returned by `adc connect` for `SERIAL`. With `adc run`, the target is available as `HDC_TARGET` and the lease ends when the command exits. Each phone has a fixed screen and loopback-only networking. Use HDC for UI automation and screenshots. Mirroring and ADB Burst require Android.

### GPU phones

Use `--performance-class gpu-accelerated` to book an ARM64 Android 15 phone with NVIDIA graphics. These phones use API 35 and a 720 × 1600 display at 320 dpi. Omit the flag for a standard device.

```sh
adc device-options
adc run --performance-class gpu-accelerated -- adb shell wm size
adc provision --performance-class gpu-accelerated --wait
```

GPU phones have a separate rate, even for workspaces with free standard devices. The CLI reads the current price from `adc device-options`, prints it to stderr and sends the quote with your request. A price change stops the booking. Only active seconds count towards usage.

By default, GPU phones stay active and billable until you release them, even if you disconnect from ADB. To set your own deadline, pass `--max-duration-seconds`. The countdown starts when you book, including queue and startup time.

The `--timeout` flag only controls how long `adc run` or `adc provision --wait` waits for a device to become ready. It defaults to 600 seconds for standard devices and 1,800 seconds for GPU phones.

`adc run` releases the phone when the command exits. For a phone booked with `adc provision`, run `adc release LEASE_ID` as soon as you finish.

### Mirror a leased device

Install [scrcpy](https://github.com/Genymobile/scrcpy) and Android SDK Platform-Tools 36.0.0 or newer.

```sh
brew install scrcpy
adc mirror LEASE_ID
adc mirror LEASE_ID --full-resolution
```

The default mirror limits the video to 960 pixels on its longest side to reduce encoding load. Use `--full-resolution` for a sharper stream. Both commands use ADB Burst on a dedicated local ADB server.

If the lease already has a standard ADB connection, run `adc disconnect LEASE_ID` before opening the mirror. Closing the scrcpy window keeps the lease and local connection active. Use `adc disconnect LEASE_ID` to close the local connection and `adc release LEASE_ID` when you finish using the device.

Use `adc connect LEASE_ID --adb-burst` to opt in without opening a mirror. Run commands against the returned serial with `ADB_SERVER_SOCKET` set to `adb_server_socket` from the command's JSON output. For a disposable lease, `adc run --adb-burst -- COMMAND` sets the socket and `ANDROID_SERIAL` for the command and releases the lease when it exits.

## GitHub Actions

For OpenHarmony, put `hdc` on PATH and pass `platform: harmonyos` to the action. Use `hdc -t "$HDC_TARGET"` in the command. The following Android example uses the default platform.

Give the runner access to `adb` and store your Cloud Devices API key as the `ADC_API_KEY` repository secret. Add this step to your workflow.

```yaml
- uses: callstackincubator/adc@v0.7.2
  with:
    api-key: ${{ secrets.ADC_API_KEY }}
    api-level: '35'
    width: '1080'
    height: '1920'
    dpi: '400'
    command: adb shell getprop sys.boot_completed
```

The action uses the same CLI and releases the device when the command exits. Set `form-factor: tv` for Android TV and `architecture: arm64` or `architecture: amd64` to require a CPU architecture. Each device setting is optional. Use `api-url` to select a different API environment.

To run on a GPU phone, select the performance class explicitly. Set `max-duration-seconds` only if you want an expiry. Use `provision-timeout-seconds` for the wait.

```yaml
- uses: callstackincubator/adc@v0.7.2
  with:
    api-key: ${{ secrets.ADC_API_KEY }}
    performance-class: gpu-accelerated
    command: adb shell wm size
```

## MCP

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and create a Cloud Devices API key in Platform. Add this configuration to an MCP client that supports local stdio servers.

```json
{
  "mcpServers": {
    "cloud-devices": {
      "command": "uvx",
      "args": [
        "--python",
        "3.12",
        "--from",
        "agent-device-cloud-cli[mcp] @ git+https://github.com/callstackincubator/adc.git@v0.7.2",
        "adc-mcp"
      ],
      "env": {
        "ADC_API_KEY": "<your-cloud-devices-api-key>"
      }
    }
  }
}
```

The server can provision, inspect, list, connect to, and release devices, and report usage. Install Android Platform Tools for Android or the OpenHarmony SDK for OpenHarmony. Run the command returned by `connect_device` on the same machine. Release the device when finished.

Use `list_device_options` to discover the available settings. Pass `platform: "harmonyos"` to `provision_device` for OpenHarmony, or `form_factor: "tv"` for Android TV. Pass `api_level`, `width`, `height`, or `dpi` to customize the device.

## Build the release archive

```sh
python3 scripts/build-release.py dist
```

Upload the generated archive to the matching GitHub release. Update the formula's version, URL, checksum, and Python resources before publishing a new release.
