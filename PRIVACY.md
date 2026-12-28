# VideoMerger privacy policy

Last updated December 28, 2026

VideoMerger is a Mac app that combines video clips, saves them to a drive, and can upload them to your own YouTube channel. It has no server. The developer does not receive, collect, sell or share any of your data.

## If you connect YouTube

The app uses YouTube API Services and asks Google for two permissions:

- **Upload videos**, to send the videos you save to your channel.
- **View your YouTube account**, to show your channel's name, check whether a date is already on your channel, and see whether an upload has finished.

It cannot edit or delete videos.

## What is kept on your Mac

- Your Google sign-in, in the macOS Keychain. The app never sees your password.
- Your channel's name and a list of uploads, in `~/Library/Application Support/VideoMerger`.
- A record of which clips have been saved, in `~/.videomerger-import`.

Your videos, their titles and their privacy setting go from your Mac directly to YouTube, and nowhere else.

## Removing access

Choose Disconnect in the app's Settings to remove the saved sign-in. You can also remove access from your [Google security settings](https://security.google.com/settings/security/permissions). Videos already uploaded stay on your channel until you delete them.

Using the upload feature means you agree to the [YouTube Terms of Service](https://www.youtube.com/t/terms). Google handles uploaded data under the [Google Privacy Policy](https://policies.google.com/privacy).

## Contact

Questions: open an issue at https://github.com/joekhosbayar/VideoMerger/issues
