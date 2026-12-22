# Three-channel video automation

Based on Claude's December 18 revival plan, updated for Seeza's December 21
instruction: Holy Heat Daily is the YouTube destination for Theology Lab and
keeps its name; Better Habit and Theology Lab receive one 16:9 episode plus
one vertical cutdown per day; Tinkletown Tales remains vertical.

## Delivery

- One vertical video per day per channel goes to YouTube Shorts, Instagram
  Reels, and TikTok through each channel's existing Buffer account.
- One 8–12 minute 16:9 episode per day goes directly to the relevant YouTube
  channel for Theology Lab and Better Habit. Buffer does not handle that upload.
  Until the YouTube secrets below exist, those two channels post shorts only.
- A single topic pack drives both versions. The vertical cutdown is a concise
  retelling of the same topic with visuals composed for phones. The long script is cached in
  queue/<channel>/long/ for stable retries.
- Cloudflare Workers AI refills short topic packs when fewer than three remain.
  It uses the existing Cloudflare keys and stops on free-tier exhaustion.
- The adult channels queue only one day ahead so image generation stays within
  the free daily allowance. Tinkletown may queue up to three days ahead.
- Every post carries the platform's AI-content disclosure.

## Credentials needed for direct YouTube uploads

Existing: TTL_BUFFER_API, TBH_BUFFER_API, TTT_BUFFER_API, CF_ACCOUNT_ID,
CF_API_TOKEN, PIXABAY_API_KEY.

New GitHub Actions secrets: YOUTUBE_CLIENT_ID, YOUTUBE_CLIENT_SECRET,
TTL_YOUTUBE_REFRESH_TOKEN, TBH_YOUTUBE_REFRESH_TOKEN.
The refresh tokens must each be authorized for YouTube upload on the intended
channel, using the same OAuth client. The code checks the resulting channel ID
against maker/channels.json before uploading. Never commit tokens or paste them
in chat. See Wall-E OS playbook PB-002 for Seeza's secret-entry route.

## Music

The renderer supports a single low-volume loop per channel. See music/README.md
for researched candidates and license handling. It does not silently reuse
copyrighted music.

## Checks

Run `python -m compileall -q maker`. A sample workflow renders the current short
pack without publishing. Check a live run and each destination after enabling.
