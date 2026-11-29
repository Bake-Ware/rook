---
description: Turn voice on or off, and choose the voice replies are spoken in (the speech plugin).
when: the person asks to talk by voice, to turn voice or the mic on or off, or to change the voice
---
# Voice

Voice is the speech plugin, built into every hub. It is off until its `engine` setting names a voice
server: then the chat dock beside every page shows a mic. The person taps the mic, speaks and taps
it again; what they said is sent to you as their message, and your replies to it are read aloud.

## Turn it on

1. Ask the person for their voice server's address if they have not said it (an http or https
   address, such as `https://voice.example.com`).
2. `setting.set {plugin: speech, key: engine, value: "<the address>"}` on worker `hub`.
3. `speech.status` on worker `hub` says whether it answers (`server.ok`). If it does not, say what it
   said and leave the setting as the person asked.
4. Tell them it is on: the mic appears in the chat after your reply (or when they open a page).

To turn it off: `setting.set {plugin: speech, key: engine, value: null}`.

## The voice

`speech.voices` lists the voices and the voice server's default. The person's own voice is the
setting `voice` (it is each person's own): `setting.set {plugin: speech, key: voice, value: "<a
voice>"}`; `null` goes back to the server's default.

## When they speak to you

A spoken message comes with a note that it was said aloud and that your reply is read aloud: answer
in a few plain spoken sentences, with no markdown, lists or links.
