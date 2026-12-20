# Security policy

## Reporting a vulnerability

Please don't open a public issue for security problems.

Report it privately through GitHub instead: open the repository's **Security** tab and choose **Report a
vulnerability**. You'll get a reply within a week. If the report is confirmed, a fix is released and
you're credited, unless you'd rather not be.

## How noredo protects you

noredo stores cached results with pickle, and loading a pickle can run code. To make sure it only ever
loads data it wrote itself for you:

- Every cached result is signed with HMAC-SHA256 using a 32-byte key stored in your user configuration
  folder, readable only by your account.
- The signature covers the function's name, its code version, the arguments and the stored bytes, so
  entries can't be swapped or edited.
- A result without a valid signature is never unpickled. It's treated as missing and recomputed.
- The state folder ignores itself in git, so it isn't committed by mistake.
- Keys, tokens and passwords stored on objects are left out of fingerprints.

## What you are responsible for

- **`NOREDO_KEY` is a password.** If you set it to share a cache, anyone who knows it can write results
  your program will load. Keep it as secret as any other credential, and don't put it in code or in git.
- **Your key file is yours.** Anyone who can read your user configuration folder can forge results for
  you. Normal file permissions protect it. Don't copy it to shared locations.
- **Job progress isn't signed.** It holds item fingerprints, short labels and error messages, never
  pickled data, so tampering with it can only make items run again or be skipped, not run code. Labels
  and error messages are shown by `noredo status`; if items or errors contain sensitive text, keep the
  state folder private.
