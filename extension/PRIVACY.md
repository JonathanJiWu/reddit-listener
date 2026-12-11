# Forum Listener: privacy policy

*Effective 11 December 2026. This policy covers the Forum Listener browser extension for Chrome, Edge and Firefox.*

**In short:** the extension sends the threads you capture to one place, the Listener app at the address you set, which you run yourself. Nothing goes to the developer or to anyone else. There is no analytics, advertising or tracking.

The extension is the browser half of Forum Listener. The other half is the Listener app, which you run on your own computer and which turns a forum thread into a digest and an audio episode. Forum Listener supports Reddit for now. It isn't affiliated with or endorsed by Reddit.

## What the extension handles

- **The thread you capture.** The extension reads a thread only when you start a capture: in the Listener app, in the extension's popup, or with the “Digest this thread” button on a thread page. It reads only that thread:
  - the post and its comments as Reddit returns them, including usernames, text, scores, timestamps and links;
  - the thread's address, and the link you started from;
  - details of the capture: how many requests it made, which replies were left unloaded, any errors, and the extension's version and mode.
- **Your settings.** The Listener app's address, the device token you copy from the app, and your capture options. They're kept in the browser's extension storage on your computer.
  - In Chrome and Edge, only the extension's own pages and background script can read them.
  - In Firefox, the extension's scripts on Reddit pages can read them too. Web pages can't, in any browser.
- **Recent results.** The outcome of each recent capture (the thread's title, the comment count and a link into the app) is kept in the browser's session storage, so the popup can show it again. The browser deletes it when it closes.
- **The page address.** The “Digest this thread” button reads the address of the Reddit page it's on, to know which thread you mean. It reads nothing else on the page, and sends nothing until you press it.

## Where it goes

- **To your Listener app, and nowhere else.** By default that's `http://localhost:8000`, on your own computer. If you set another address, the browser asks you to allow it first. Each upload includes your device token, so the app knows it comes from you.
- **Requests to Reddit go from your browser to reddit.com**, as they do when you open a page there, with your logged-in session. The extension doesn't read, store or send your Reddit password or cookies.
- **Nothing is sent to the developer**, to analytics or advertising services, or to anyone else. The extension doesn't load or run code from the internet.

## What the Listener app does with it

The app is separate software that you run and control. It keeps captures in its data folder on your computer. If you give it an Anthropic API key, it sends thread text to Anthropic's API to write digests. Without a key, everything stays on your computer. The [README](../README.md) has the details.

## Permissions

| Permission | Why |
|---|---|
| `tabs` | Reads the address of the thread's tab, which resolves share links. Opens a background tab for a capture and closes it afterwards. |
| `scripting` | Runs the capture in the thread's tab. |
| `storage` | Keeps your settings and recent results. |
| reddit.com and redd.it | Reads the thread you capture, and shows the “Digest this thread” button. |
| localhost and 127.0.0.1 | Talks to the Listener app on your own computer. |
| Any other address (optional) | Asked for only if you set the app's address to somewhere other than your own computer, and only for that address. |

## How the data is used

The extension uses this data only to deliver the captures you start to your Listener app. It doesn't sell or share it, or use it for advertising or for anything else. Its use of data follows the Chrome Web Store User Data Policy, including the Limited Use requirements.

## Deleting your data

- Removing the extension deletes its settings and recent results.
- Threads you've already captured are in your Listener app's data folder. Delete them in the app, or delete the folder.

## Changes

Changes to this policy are recorded in [this file's history](https://github.com/JonathanJiWu/reddit-listener/commits/main/extension/PRIVACY.md), and the date at the top changes with them.

## Contact

Questions or problems: [open an issue](https://github.com/JonathanJiWu/reddit-listener/issues).
