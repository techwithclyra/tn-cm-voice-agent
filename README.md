# Makkal Udhavi: Tamil/English AI voice assistant (demo)

> **Unofficial demo.** This project is not affiliated with, endorsed by, or operated for the Government of Tamil Nadu or the Chief Minister's office. Complaint reference numbers it gives are not registered anywhere official. For real grievances, use the official government channels. The default greeting names the CM's office only as sample wording for a pitch or demo; change `OFFICE_NAME_TA` / `OFFICE_NAME_EN`, and don't run it publicly under that name without the office's written permission.

A browser voice assistant (Tamil and English) that:
- answers welfare-scheme questions, using **only** the entries in `schemes.json`
- registers citizen grievances in `grievances.jsonl` and gives back a reference number (`TNCM-YYYYMMDD-XXXX`)
- checks a grievance's status by its reference number

It says it is an AI and speaks with a Gemini text-to-speech voice, falling back to the browser's voice. It does not imitate the Chief Minister or any other real person, and no photo of a real person is included in this repo. You can add an authorised logo at `assets/office-logo.png`.

The AI is **Google Gemini** on its free tier. The server uses only the Python standard library, so there's nothing to `pip install`.

## Setup
1. Get a free key at https://aistudio.google.com/apikey (sign in with a Google account, then **Create API key**).
2. Open `.env` and replace `paste-your-key-here` with your key, then save.
3. Run:
   ```powershell
   python server.py
   ```
4. Open http://localhost:8000 in **Chrome or Edge** and allow the microphone.

For Tamil speech output, Windows needs a Tamil voice: Settings → Time & language → Speech → Add voices → Tamil.

To show an official, authorised office logo in the header, save it as `assets/office-logo.png`.

Optional `.env` settings: `GEMINI_MODEL` (default `gemini-2.5-flash`) and `CM_HELPLINE`.

## On your phone
Running the server also serves `https://<this-PC's-IP>:8443` on your Wi-Fi, because phones only allow the mic over https. The certificate is self-signed, so tap **Advanced → Proceed** when the phone warns about it.

## Credits
District boundaries in `assets/tn-districts.json` are simplified from [guneetnarula/indian-district-boundaries](https://github.com/guneetnarula/indian-district-boundaries), MIT License; see `assets/tn-districts-LICENSE.txt`.

## Before real use
- `schemes.json` holds **SAMPLE placeholders**. Replace them with verified details from official notifications.
- The free Gemini tier has rate limits, and Google may use free-tier data to improve its products. Use a paid tier for real citizen data.
- Move the grievance store from a JSONL file to a database, and add login and access control for staff.
