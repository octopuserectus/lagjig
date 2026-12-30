# lagjig

Measures input lag with a cheap RP2040 board and a phototransistor taped to your
monitor. The board acts as a USB keyboard: it presses a key, waits for the screen
to light up, and does that a few hundred times. You can also wire it to a button
on your controller to include the controller's own lag.
All the code here was written by an LLM.

## Parts

- [Adafruit Feather RP2040 with USB Type A Host](https://www.adafruit.com/product/5723)
- Phototransistor for visible light. I used a TEPT4400. Photoresistors are too
  slow, and IR receivers can't see a monitor.
- 12k resistor

```
3V3 ──[ 12k ]──┬── A0
               │
        phototransistor
               │
GND ───────────┘
```

If it doesn't react to light, flip the phototransistor around.

For a controller, solder a wire from `A1` to the non-ground side of a button.
Leave the controller plugged into the same PC.

## Firmware

Download the zip from
[Releases](https://github.com/octopuserectus/lagjig/releases) and unpack it. Hold
BOOTSEL while plugging the board in, then copy `lagjig.uf2` to the drive that
shows up.

To build it yourself, you need the
[Pico SDK](https://github.com/raspberrypi/pico-sdk) and `arm-none-eabi-gcc`. Very
new versions fail to link; the one in Ubuntu 22.04 works.

```sh
cp $PICO_SDK_PATH/external/pico_sdk_import.cmake .
cmake -B build -G Ninja -DPICO_BOARD=adafruit_feather_rp2040 -DLAGJIG_USB_HOST=OFF
cmake --build build
```

The result is `build/lagjig.uf2`.

It presses Z. For another key, build it with `-DLAGJIG_KEYCODE=` with its USB HID code.

## Usage

You need Python 3.8+ on Windows or Linux. For plots, also
`pip install matplotlib`.

You also need something to measure: a game where pressing Z makes part of the
screen flash, then go back to how it was within half a second or so.

**1. Tape the sensor** over the part of the screen that flashes.

**2. Start recording**, with the board still unplugged. Run this in the folder
with `lagjig.py`. `vsync-on` is just a name for this run, call it what you like:

```sh
python lagjig.py record vsync-on -n 300
```

It says `Waiting for the jig`.

**3. Plug the board in and click on the game.** After three seconds the board
starts pressing Z about once a second, and the terminal counts the trials.
Don't touch anything until it gets to 300, which takes about five minutes. If the
count stays at 0, press Ctrl+C and see [Problems](#problems).

**4. Unplug the board**, or it will keep typing Z into whatever you click on.

You get something like this, and a full report and a plot in `captures/`:

```
median                21.09 ms      1.27 frames
mean                  21.18 ms      1.27 frames
p95                   28.43 ms      1.71 frames
max                   81.58 ms      4.90 frames
fixed part            11.35 ms      95% CI 10.93 to 11.88
```

The median is the typical time from key press to flash. Part of it is just
waiting for the game's next frame, which is different on every press. The fixed
part is what's left without that wait.

**5. Change one thing and record again**, then compare the two:

```sh
python lagjig.py record vsync-off -n 300
python lagjig.py compare vsync-on vsync-off
```

```
fixed part            -4.90 ms      95% CI -5.66 to -4.26
```

Here the second run was about 5 ms faster. If the CI range includes 0, there may
be no difference at all. Don't move the sensor between runs. The sensor and the
monitor add some lag too, so the difference means more than either number alone.

**With a controller** wired to `A1`, it's the same, except you press the button
yourself, about once a second. After your first press the board stops typing Z.

Other things you might need:

- `python lagjig.py list` shows your runs, `python lagjig.py report vsync-on`
  shows one again.
- `--fps 120` if the game doesn't run at 60 fps.
- `--refresh 144` if the sensor isn't on your main monitor.

## Problems

- **Only timeouts:** run `record -v` and look at `moved=`. `NO` means bad wiring,
  `yes` means the sensor is pointed at the wrong spot.
- **`IMPOSSIBLE` readings:** the sensor sees the board's LED or a flickering
  backlight.
- **`tap=0` all the time:** the button wire is on the ground side.
- **Port won't open on Linux:** the script tells you which group to join.

Plugging a controller into the board's own USB port is supported in theory, but I
never tested it.

## License

[0BSD](LICENSE)
