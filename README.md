<!-- BEGIN AUTO-GENERATED HEADER -->

[![Release](https://img.shields.io/github/v/release/natekspencer/ha-oasis-control?style=for-the-badge)](https://github.com/natekspencer/ha-oasis-control/releases)
[![Marketplace Badge](https://img.shields.io/badge/Marketplace-catalog-41BDF5.svg?style=for-the-badge)](https://my.home-assistant.io/redirect/hacs_repository/?owner=natekspencer&repository=ha-oasis-control&category=integration)
[![Buy Me A Coffee/Beer](https://img.shields.io/badge/Buy_Me_A_☕/🍺-F16061?style=for-the-badge&logo=ko-fi&logoColor=white&labelColor=grey)](https://ko-fi.com/natekspencer)
[![Sponsor on GitHub](https://img.shields.io/badge/Sponsor_💜-6f42c1?style=for-the-badge&logo=github&logoColor=white&labelColor=grey)](https://github.com/sponsors/natekspencer)

![Downloads](https://img.shields.io/github/downloads/natekspencer/ha-oasis-control/total?style=flat-square)
![Latest Downloads](https://img.shields.io/github/downloads/natekspencer/ha-oasis-control/latest/total?style=flat-square)

<!-- END AUTO-GENERATED HEADER -->

<img alt="Oasis Control icon" src="custom_components/oasis_mini/brand/icon@2x.png" width="128">

# Oasis Control for Home Assistant

Home Assistant integration for Oasis kinetic sand art devices.

<!-- BEGIN AUTO-GENERATED INSTALLATION -->

<!-- ha-marketplace:exclude-start -->

## ⬇️ Installation

### Marketplace (Recommended)

[![Open your Home Assistant instance and open a repository in the Marketplace.](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=natekspencer&repository=ha-oasis-control&category=integration)

This integration is available in the Home Assistant Marketplace.

1. Use the **My Home Assistant** badge above, or in Home Assistant go to **Settings** > **Marketplace**
2. Search for `Oasis Control` and select it
3. Select **Install**
4. Restart Home Assistant if prompted

> ℹ️ Requires Home Assistant 2026.12 or later.

### Manual

If you prefer manual installation:

1. Download or clone this repository
2. Copy the `custom_components/oasis_mini` folder to your Home Assistant `custom_components` directory
3. Restart Home Assistant

> ⚠️ Manual installation will not provide automatic update notifications. Marketplace installation is recommended unless you have a specific need.

<!-- ha-marketplace:exclude-end -->

## ➕ Setup

Once installed, you can set up the integration by clicking on the following badge:

[![Open your Home Assistant instance and start setting up a new integration.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=oasis_mini)

Alternatively:

1. Go to [Settings > Devices & services](https://my.home-assistant.io/redirect/integrations/)
2. In the bottom-right corner, select **Add integration**
3. Type `Oasis Control` and select the **Oasis Control** integration
4. Follow the instructions to add the integration to your Home Assistant
<!-- END AUTO-GENERATED INSTALLATION -->

## 📡 Connecting to your Oasis

The integration talks to each Oasis over the best connection available, in this order:

1. **Local network (HTTP)** – fastest and doesn't depend on the cloud. Requires HTTP mode (see below).
2. **Bluetooth** – used when HTTP isn't available and the table is in range of Home Assistant's Bluetooth (on by default).
3. **Cloud (MQTT)** – the last resort; requires **Remote access** to be active on the device.

It switches automatically as connections come and go. The **Connection type** diagnostic sensor on each device shows which one is in use (`Local network`, `Bluetooth`, `Cloud` or `Disconnected`).

The **Connection** diagnostic sensor shows whether the table is reachable and has answered recently. It turns to `Disconnected` as soon as no connection works (when **Connection type** shows `Disconnected`) or when nothing has been heard from the table for 3 minutes, and only changes state when that happens, so it suits alerts and automations.

If the Oasis cloud is down, tables that were set up before keep working over the local network and Bluetooth, including after a Home Assistant restart. Track images and names that come from the cloud may be missing until it's back.

### Enabling HTTP mode

Newer firmware turns off the table's local HTTP interface by default. To turn it on:

1. Make sure your phone has Bluetooth on and is near the table.
2. Open the **Oasis Control** app and go to your device's settings page.
3. Tap the **serial number** 10 times. The app counts down the last few taps, then enables HTTP mode.

Home Assistant finds the table's IP address (from the Oasis cloud, the table itself, or DHCP discovery) and picks up the local connection within a minute. No restart of Home Assistant is needed.

> ⚠️ **HTTP mode turns off whenever the table restarts** (a power cut, a reboot or a firmware update). Turn it back on in the app as above, or press the table's **Enable HTTP mode** button in Home Assistant (under the device's configuration entities). The button is available while Home Assistant is connected to the table over [Bluetooth](#bluetooth), which it reconnects as soon as the local connection is lost. Pressing it switches to the local connection right away.

> ⚠️ **New tracks may fail to download while HTTP mode is on.** The table may skip them, drop off the network or show a red light. If that happens, unplug the table and plug it back in, which also turns HTTP mode off. Play the new tracks once with it off so the table stores them, then turn it back on.

> 💡 Give the table a DHCP reservation on your router so its IP address doesn't change.

### Bluetooth

When the Home Assistant [Bluetooth integration](https://www.home-assistant.io/integrations/bluetooth/) is set up (a Bluetooth proxy works), Home Assistant connects to tables in range over Bluetooth whenever the local network (HTTP) isn't available. While HTTP works, Home Assistant disconnects from Bluetooth, and reconnects as soon as HTTP is lost. Over Bluetooth the table pushes playback updates instantly, and Home Assistant asks it for its other settings every 10 seconds.

The table accepts a single Bluetooth connection, so while Home Assistant holds it the Oasis Control app can't connect over Bluetooth. To free it for the app even when HTTP isn't available, turn off the table's **Connect over Bluetooth** switch (under the device's configuration entities). This only stops Home Assistant connecting; the table's own Bluetooth stays on. Turning it back on reconnects; neither requires a restart.

### Remote access inactive

If the Oasis Control app shows **Remote access inactive**, the table can't be controlled remotely through the Oasis cloud, so Home Assistant can't reach it over the cloud connection either. Use HTTP mode or Bluetooth instead. Tapping that message in the app and setting up the table's Wi‑Fi again may restore remote access, but it doesn't always work: the app may ask you to contact Oasis support instead.

These diagnostic entities show the related status in Home Assistant:

- **Remote access** (binary sensor, disabled by default): the same state as the app: `Active` or `Inactive`. It's read over Bluetooth when Home Assistant connects (the last reading is kept while it's using HTTP instead), or shown as `Active` while the table is reporting through the cloud, and is unknown otherwise.
- **Connection type** and **Connection**: how Home Assistant is reaching the table, and whether it's responding. While the table isn't responding, for example while it's offline or installing a firmware update, its other entities show as unavailable rather than its last known state. These two, the **Bluetooth** switch, **Restart**, **Enable HTTP mode** and the firmware update entity stay available.
- **Wi‑Fi status** (disabled by default): whether the table reports being connected to Wi‑Fi.

#### Resetting the cloud connection

A table can reach the Oasis cloud but not the server it's controlled through, so its remote access stays inactive. The Oasis Control app reports this as port 8883 being blocked, even when it isn't. Resetting the table's cloud certificates usually fixes it, and this needs Bluetooth.

When Home Assistant reads this state from the table over Bluetooth, it raises a repair under **Settings → System → Repairs**. Select it and confirm to reset the certificates. The repair resolves once the table reconnects to the cloud. The table stays connected to Wi‑Fi during the reset and can take up to two minutes to reconnect to the cloud. If it doesn't reconnect, check that your network allows outgoing connections on port 8883.

## 💡 LED effects

Many LED effects set their own colors, such as Rainbow, Flickering Candles and Firefly Flicker. While one of these is active, the table ignores the light's color, as in the Oasis Control app. The light then shows only brightness and effect, with no color. If you set a color anyway, the table stores it but only shows it once you choose an effect that uses a custom color, such as Solid, Comet or Sparkle. A message explaining this is logged at info level. Speed and brightness work with every effect.

The effect list comes from the Oasis cloud, which is checked once a day, so new effects appear without updating the integration. A copy is bundled for when the cloud can't be reached. If the table reports an effect that isn't in the list yet, the light shows it as "Effect" followed by its number, such as `Effect 48`, until the list updates. Effects can be renamed in the cloud, so check your automations if one stops selecting the right effect.

Tables with two LED strips get a **Bottom LED** light and **Bottom LED speed** alongside the main strip's, which are then named **Top LED** and **Top LED speed**. Each strip has its own effect, color, speed and brightness. The bottom strip's entities are added as soon as the table is known to have one, from its model in the Oasis cloud or once it reports that strip's state.

## 🎬 Actions

The media player entity supports various actions, including managing the playlist queue. You can specify a track by its ID or name. If using a track name, it must match an entry in the [tracks list](custom_components/oasis_mini/pyoasiscontrol/tracks.json). To specify multiple tracks, separate them with commas. An example is below:

```yaml
action: media_player.play_media
target:
  entity_id: media_player.oasis_mini
data:
  media_content_id: 63, Turtle
  media_content_type: track
  enqueue: replace
```

---

<!-- BEGIN AUTO-GENERATED FOOTER -->

## ❤️ Support Me

I maintain this Home Assistant integration in my spare time. If you find it useful, consider supporting development:

- 💜 [Sponsor me on GitHub](https://github.com/sponsors/natekspencer)
- ☕ [Buy me a coffee / beer](https://ko-fi.com/natekspencer)
- 💸 [PayPal (direct support)](https://www.paypal.com/paypalme/natekspencer)
- ⭐ [Star this project](https://github.com/natekspencer/ha-oasis-control)
- 📦 If you’d like to support in other ways, such as donating hardware for testing, feel free to [reach out to me](https://github.com/natekspencer)

## 📈 Star History

[![Star History Chart](https://api.star-history.com/chart?repos=natekspencer/ha-oasis-control&type=date&legend=top-left&sealed_token=n9TbiL627kWZF3nZ9mlqtnBMAEJG1cY4JTLrbad6LVY3S7UoBAgjPPro4yMx5DfBlVx6elYEiYr7u2IV17EjJiwp2_STvx3ULL5Tf59qNJHtamOyqZaF6jGTtLHhLHqhTMDKF1Ubq86nb2IaZrTiiK5qVNdMwtfYbJbQMPJUFVVVNwogZ3Ch2CqFtFXI)](https://www.star-history.com/?repos=natekspencer%2Fha-oasis-control)

<!-- END AUTO-GENERATED FOOTER -->
