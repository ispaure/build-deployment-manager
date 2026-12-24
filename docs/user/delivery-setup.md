# Set up delivery destinations

Open **Project settings → Delivery** and select the provider. The sidebar shows
the same provider pages across projects. Unavailable pages explain why delivery
is disabled. Each project supplies the fields for the providers it supports.
Select **Help** beside a field for the exact input and a link to the provider’s instructions.

Each setting lives at the level where it changes:

- **Manager settings → Accounts**: what several projects share. This covers
  credentials, the Firebase project, and the tester groups an account offers.
- **Project settings → Delivery → provider**: what every preset of this project
  shares. This covers which account it uses (listed first), app identifiers, the
  default tester group and default notes.
- **Choose work → Delivery**: what a preset or a single run changes. A group is
  picked from the account's list; values still at their saved setting fold into
  one **Saved settings** line.

Review the destination and recipient group before starting a run.

## TestFlight

In App Store Connect, choose **Apps → your app → General → App Information**.
Use the numeric **Apple ID** shown for that app. TestFlight looks up the app
record using this number. The **Bundle ID** identifies the signed app, the **SKU**
is for inventory, and your Apple Account is your sign-in. API key and issuer IDs
belong to authentication. A project can guard the app’s identity in its tracked
configuration and show it here as read-only.
[Apple App Information reference](https://developer.apple.com/help/app-store-connect/reference/app-information/app-and-compliance-information)

For an external recipient group, choose **Apps → your app → TestFlight →
External Testing** and copy the group’s displayed name. Add it to the App Store Connect account's
**Tester groups** in Manager settings. The project's default group and “what to
test” text are on this TestFlight page.
[Apple external testing groups](https://developer.apple.com/help/app-store-connect/test-a-beta-version/invite-external-testers)

An internal group set to get every build receives each processed build from
Apple, which refuses an explicit add. The Manager skips that add when Apple's
listing marks the group, and records Apple's refusal as a warning in the
delivery receipt otherwise. Either way the run finishes as delivered.

## Firebase

In Firebase Console, choose the project and open **Project settings → General →
Your apps**. Select the Android app with the package name that matches the build
and copy its **App ID**, in the form `1:1234567890:android:0a1b2c3d4e5f67890`.
This is the value passed to App Distribution as `--app`. Firebase lists the
project ID, Android package name and API key separately.
[Firebase App ID location](https://firebase.google.com/support/faq/index#find-app-id) ·
[Firebase App Distribution CLI](https://firebase.google.com/docs/app-distribution/android/distribute-cli)

In **App Distribution → Testers & Groups**, open the existing group and copy its
alias, for example `qa-team`. Add it to the Firebase account's **Tester groups**
in Manager settings. The default group and release notes are on this Firebase
page.
[Firebase tester group aliases](https://firebase.google.com/docs/app-distribution/android/distribute-cli)

## GitHub

Open the destination repository and copy its owner and repository name in the
form `owner/repository`. If the project asks for a workflow filename, look in
`.github/workflows` in that repository and copy the filename including its
`.yml` or `.yaml` extension. The Actions tab can show a separate display name.
[GitHub repository reference](https://docs.github.com/en/rest/repos/repos#get-a-repository) ·
[GitHub Actions workflow files](https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax)

In **Project settings → Delivery → GitHub**, choose the **GitHub account** from
the Manager's accounts; its login method comes with it. **Not set** tries the
`GH_TOKEN` variable, then the Git credential helper. Older fallback fields are
under **Advanced → Legacy**.

Hosted workflows use the credentials configured under **Settings → Secrets and
variables → Actions** in the destination repository. Use the names required by
the workflow. Local account references stay on this computer.
[GitHub Actions secrets](https://docs.github.com/en/actions/how-tos/write-workflows/choose-what-workflows-do/use-secrets)

## Account references

Accounts belong to the Manager, not to one project. Open **Manager settings… →
Accounts** (the button's arrow opens it directly) to add an App Store Connect API key, a
Firebase login and project, a Google Play service account or a GitHub login. The page
lists accounts under each service; a service without one offers **Add … account**.
Select an account to see its login method, files, Firebase project, tester groups
and whether its files are found, then **Edit…** or **Remove** it.
For Firebase and App Store Connect, list the account's existing **Tester
groups**: type a name and press Return or **Add**, double-click a name to
rename it, or select it and choose **Remove**. Group fields in Project settings and Choose work
offer these names in a dropdown.
Credential files are kept once under `credentials/<service>/<account>/` in the
Manager's application data folder; leave **Keep a copy in the Manager's
credential folder** checked to copy a downloaded file there. In **Project
settings…**, each account, key, Firebase project, tester group or test machine field is a dropdown of
the Manager's entries by name. To use one that is missing, choose **Add in
Manager settings…** at the bottom of the list; the dropdown refreshes when you
return. A saved value that is not in Manager settings stays as **Not in Manager
settings** until you add it there. When adding a GitHub account for an
environment-based reference, enter the variable name such as `GH_TOKEN`. For a credential helper,
use the reference configured on the machine. Keep token values in the
credential provider.
[GitHub credential setup](https://docs.github.com/en/get-started/git-basics/caching-your-github-credentials-in-git)

When a project requests a local App Store Connect authentication JSON or a
private key, use **Locate…** to select the existing file in protected storage
outside the checkout. Follow the project's setup instructions for the JSON
format. App Store Connect lists API key details under **Users and Access →
Integrations**.
[Apple App Store Connect API keys](https://developer.apple.com/help/app-store-connect/get-started/app-store-connect-api)

## Apple signing

Set the Apple team once in **Manager settings… → Apple signing**: the team ID and
the development profile style (Automatic). Every project without its own team
uses it. The page lists each signed project, its team and profile, and whether
each comes from the **Project setting** or the **Manager general setting**.
Select a project and choose **Reset project to general** to drop its own values.
Its **Project settings → Builds & signing → Apple signing** rows show the same
origin, and Reset there also returns to the general setting. Without the GUI,
run `build-manager settings apple --team TEAM --style automatic`. To make one
project inherit again, run `build-manager settings apple --project PROJECT
--reset-team` (and `--reset-profile` for its profile choice).

Settings a project no longer declares, such as signing keys from before the
Manager owned Apple signing, stay in its private settings file until retired.
`build-manager settings retire-keys --project PROJECT` lists them. Add `--apply`
to remove them, or `--key KEY` to remove one. Their values are kept in
`retired-settings/<time>.json` beside the settings file. Declared keys and the
Manager's own `apple.*`, `devices.*` and `config.*` keys are never retired: reset
those in Project settings instead.

For a manual signing reference under **Builds & signing → Apple signing**, use
the App Store Connect provisioning profile for that target’s bundle ID and team.
Download the profile from **Certificates, Identifiers & Profiles → Profiles** and
keep it in protected storage outside the checkout. If the project supports
automatic signing, follow its instructions for leaving manual references empty.
[Apple provisioning profiles](https://developer.apple.com/help/account/provisioning-profiles/create-an-app-store-provisioning-profile)

[User guide](user.md)
