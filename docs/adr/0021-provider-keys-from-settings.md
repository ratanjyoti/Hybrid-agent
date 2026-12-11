# ADR 0021: Save provider API keys from the Settings page

- Status: accepted
- Date: 2026-12-11
- Changes: plan 7 (Settings, "Providers" card) and plan 12 (keys come only from `.env`). Keys may now also be saved in
  the app.

## Context
- **The owner's request:** "add option for adding own api key on frontend".
- **Before.** Model keys could only be set in `.env`, followed by a restart of the api and the worker. The Settings
  page listed the variable names to set.
- **Deployed use.** The frontend runs on Vercel and the backend on the owner's PC (ADR 0019). Editing `.env` needs
  the PC, which is not always at hand.

## Decision
- **Where keys are saved.** In the existing `settings` table, in a row with key `provider_keys`. Each entry holds:
  - the encrypted value;
  - the last 4 characters;
  - when it was saved.
- **Encryption.** Fernet (from `cryptography` 51.0.1, a new dependency), with a key derived from `APP_SECRET_KEY`:
  SHA-256 of a fixed label plus the secret. The database never holds a key in plain text.
- **Which keys win.** A key saved in the app wins over `.env`. Removing it falls back to `.env`.
  - The router reads keys through `keystore.stored_env`, a mapping that lays the saved keys over `os.environ`.
  - Each process keeps a decrypted copy in memory. It is reloaded at most every 5 s, at these points:
    - the start of each turn;
    - the models API;
    - `/auth/me`;
    - the start of an evaluation (forced reload).
  - A saved key is therefore used from the next turn on, with no restart.
- **API** (`/api/v1/settings/provider-keys`, signed in, same-origin checks as the rest):
  - `GET` lists the keys that some endpoint in `models.yaml` uses. For each it gives the name, a label, the source
    (`app`, `env`, `unreadable` or none), the last 4 characters and the save time.
  - `PUT /{name}` saves a key (8 to 1000 characters, trimmed). `DELETE /{name}` removes it.
  - Other names are refused with `unknown_key`. Values are never returned, logged or echoed in errors.
- **UI.** The Settings page's Providers card lists the keys. Each row shows one of these states:
  - "Saved here ··· abcd";
  - "From .env ··· abcd";
  - "Cannot be read";
  - "Not set".

  "Add key" or "Replace" opens a password field. "Remove" asks for a second click. A note says that `.env` still
  works, that a key saved here wins, and that keys are used only when `LLM_MODE=live`.
- **Last 4 characters.** They are shown only for keys of 12 or more characters, so a short value is not half
  revealed.

## Consequences
- **Anyone who can sign in can change the keys.** The app has one owner account, so in practice this is the owner.
  Behind the public tunnel (ADR 0019) a stolen password would also expose spending on these keys. It would not
  expose the keys themselves.
- **`APP_SECRET_KEY` binds the saved keys.** If it changes, saved keys show "Cannot be read" and are not used
  (`.env` values still are). Saving them again fixes it. A database backup without `.env` does not reveal the keys.
- **Workers see changes within 5 s.** A turn that is already running keeps the key it started with.
- **Unused providers are hidden.** Together, Fireworks and DeepSeek are not used by any model in `models.yaml` today,
  so the page does not list them. If a model starts using them, they appear.
- **Tests:**
  - `tests/integration/test_provider_keys.py`:
    - save, list, use and remove: routing sees the key, the table holds no plain text, an app key wins over `.env`,
      and removal falls back to `.env`;
    - bad requests never echo the value;
    - a key encrypted under another secret shows as unreadable and can be saved again;
    - requests that are not signed in, or that come from another site, are refused.
  - `tests/unit/test_core.py::test_keystore_encryption_and_overlay`.
  - A browser run on the live stack saved and removed a dummy key. The full key never appeared in the page, and the
    table was empty afterwards.
  - Screenshots `settings-keys-*` at 1440x900 and 390x844, light and dark. The last 4 characters in them are made up.
