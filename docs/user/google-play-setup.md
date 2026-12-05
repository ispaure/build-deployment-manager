# Set up Google Play internal testing

Google Play internal testing works like TestFlight on Android: up to 100 testers
open a link, accept once, and install from the Play Store. They get no extra
tester app, no "install unknown apps" prompt, and updates arrive through the
Play Store. It runs alongside Firebase App Distribution: nothing about the Firebase
flow changes. This guide covers the one-time setup for Yasashii Karaoke,
Catcade Party and Logistics.

| App | Package name |
| --- | --- |
| Yasashii Karaoke | `io.github.ispaure.yasashiikaraoke` |
| Catcade Party | `io.github.ispaure.catcade` |
| Logistics | `io.github.ispaure.logisticsmobile` |

## 1. Create the Play developer account (once)

1. Go to <https://play.google.com/console/signup> and sign in with the Google
   account that will own the apps.
2. Choose **Yourself** (a personal account). An organization account needs a
   D-U-N-S number and is only worth it if you have a company.
3. Fill in the developer name. It's shown on the store, and you can change it
   later. Add a contact email and phone number.
4. Pay the one-time US$25 fee.
5. Complete identity verification: a government ID, plus a check of your email,
   your phone, and access to an Android device through the **Play Console**
   app. Review can take from a few hours to a few days.

New personal accounts have one rule that matters later: before an app can go to
**production** (the public store), it needs a closed test with at least 12
opted-in testers for 14 days in a row. **Internal testing has no such
requirement**, so it's available as soon as the account is verified.

## 2. Create each app (three times)

In Play Console, choose **Create app**:

- **App name**: the name testers see, such as Yasashii Karaoke.
- **Default language**: English (United States) – en-US. The upload tool writes
  release notes in en-US.
- **App or game**: App for Yasashii and Logistics; Game for Catcade.
- **Free or paid**: Free.
- Accept the declarations.

The package name isn't typed here: the first bundle you upload fixes it, and it
can never change.

## 3. Add testers

For each app, open **Test and release → Testing → Internal testing → Testers**:

1. **Create email list**, for example "Friends". Add the Google account email
   (usually Gmail) each tester uses on their phone. You can reuse one list
   across all three apps.
2. Tick the list and **Save**.
3. Copy the **opt-in link** shown on that page. You'll send it to testers later.

## 4. Make the first release by hand (once per app)

The Play API can't create an app's first release, so upload the first bundle in
Play Console. First build a signed bundle with the Build Manager presets below.
This also creates the app's upload key the first time (see section 7):

| App | Preset | Signed bundle |
| --- | --- | --- |
| Yasashii Karaoke | **Android Google Play Bundle** | `yasashii-karaoke-play.aab` in the run's artifacts |
| Catcade Party | **Android Google Play bundle** | `catcade-play.aab` in the run's artifacts |
| Logistics | **Android Google Play preparation** | `mobile_build/build/play/<number>/Logistics-play.aab` |

Then, in Play Console:

1. Open **Internal testing → Create new release**.
2. If asked about app signing, keep **Google-generated key** (Play App Signing)
   and continue.
3. Upload the `.aab`. Play registers its key as the app's upload key.
4. Add release notes, then **Next → Save and publish**.

If the dashboard lists setup tasks that block testing (such as the privacy
policy or app access), complete the ones it marks as required, then roll out.
After this first release, new builds upload directly.

## 5. Give the scripts API access (once)

The scripts sign in as a Google Cloud **service account**:

1. Open <https://console.cloud.google.com>. Pick an existing project (the
   Firebase project `logisticks-86724` works) or create a new one.
2. Go to **APIs & Services → Library**, search for **Google Play Android
   Developer API**, and click **Enable**.
3. Go to **IAM & Admin → Service accounts → Create service account**. Name it
   something like `play-upload`. Skip the optional role steps.
4. Open the new account, go to **Keys → Add key → Create new key → JSON**, and
   download the file.
5. Move the key to the location the scripts read, and make it private:

   ```sh
   mkdir -p ~/Library/Application\ Support/BuildDeploymentManager/credentials/google-play
   mv ~/Downloads/<downloaded-key>.json ~/Library/Application\ Support/BuildDeploymentManager/credentials/google-play/service-account.json
   chmod 600 ~/Library/Application\ Support/BuildDeploymentManager/credentials/google-play/service-account.json
   ```

6. Back in Play Console, open **Users and permissions → Invite new users**.
   Paste the service account's email (it ends in `.iam.gserviceaccount.com`).
   Under **App permissions**, add the three apps with **Release apps to testing
   tracks** and **View app information**. Then **Invite user**. A service account
   doesn't need to accept the invitation.

Check access for each app (permissions can take a few minutes to apply):

```sh
.venv/bin/python -B src/tooling/play_release.py check            # Yasashii or Catcade
PYTHONPATH=Python mobile_build/.venv/bin/python -m mobile_build.deployment.play_deploy --check   # Logistics
```

In Logistics, **Settings → Google Play** shows the key path it uses
(`auth.google_play_reference`).

## 6. Release new builds

Google Play runs alongside Firebase: Firebase presets and deliveries are
unchanged, and you can send the same build number to both. Raise the Android
build number as you do for Firebase. Play rejects a `versionCode` it has seen
before.

**Logistics:** in a delivery journey, tick **Google Play · Android testers**
(with or without Firebase), or run the **Reviewed Google Play distribution**
preset. The manager runs the Android gates, builds and signs the bundle, and
uploads it to the track once you start the reviewed plan, just like Firebase.
The shared tester message also fills in the Play release notes.

**Yasashii and Catcade:** run the **Android Google Play Bundle** preset, then
upload that run's bundle:

```sh
.venv/bin/python -B src/tooling/play_release.py release <run artifacts folder> --skip-build --notes "What to test"
```

`release <folder> --notes …` without `--skip-build` builds, signs and uploads in
one go.

Internal testers usually get the update within minutes.

### What testers do

1. Open the opt-in link on their phone, signed in with the email you listed.
2. Tap **Become a tester**, then **Download it on Google Play**.
3. If they installed the app from Firebase before, uninstall it first. The Play
   copy is signed with a different key, so Android won't update over the
   Firebase copy, and their local app data is lost with the uninstall.

## 7. Back up the keys

| File | What it's for | If lost |
| --- | --- | --- |
| `credentials/<package>/play-upload.p12` + `play-upload.json` | Upload key and its password, created by the first `bundle` | Request an upload key reset in Play Console → **App integrity**; uploads stop until Google approves it |
| `credentials/google-play/service-account.json` | API access for all apps | Delete the key in Google Cloud and create a new one |

Both live under `~/Library/Application Support/BuildDeploymentManager/`. Back
them up with the Logistics beta keys. Google keeps the real app signing key, so
losing the upload key is recoverable.
