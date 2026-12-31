# Indian Railways Fare Display (Pygame)

A lightweight desktop fare display port using Python, Pygame, and pyserial. It keeps the Indian Railways logo and the original ticket screen layout, and reads UTS and PRS data from a configured serial port.

## Run

Install Python 3.10 or newer, then run:

```powershell
py -m pip install -r requirements.txt
py main.py
```

On Linux or macOS, use `python3` in place of `py`.

On Raspberry Pi, the interface uses DejaVu Sans for English when installed. If the English labels are still blank, install the system font with `sudo apt install fonts-dejavu-core` and restart the app.

On Linux, the default serial port is `/dev/ttyUSB0`. The app accepts either `ttyUSB0` or `/dev/ttyUSB0` in settings and normalizes Windows `COM` names to the Linux default. Use Admin Settings to select the actual device if the adapter appears as a different port.

## Controls

- `Ctrl+A` opens Admin Settings.
- `Ctrl+Shift+D` opens the Developer Console.
- `F` toggles fullscreen.
- `Escape` returns to the dashboard from the Developer Console.

Settings are stored in `config.json` beside `main.py`. Keep the `assets` directory beside `main.py` when copying the app; it contains the railway logo. The serial port is reopened automatically after changing the port or baud rate. Missing or disconnected devices are retried every three seconds.

## Configuration fields

The settings screen edits the serial port, baud rate, railway zone, station, operator name and code, window number, shift number, and scrolling message. A serial operator name takes precedence over the configured name. The operator code appears in the top header; window and shift values stay in settings and do not join the operator name. A QR code is rendered for PRS QR frames. If `qrcode` is unavailable, its URL is shown in the QR area instead.

The original Electron files and frontend bundle remain in the project; `main.py` is the Python/Pygame application entry point.
