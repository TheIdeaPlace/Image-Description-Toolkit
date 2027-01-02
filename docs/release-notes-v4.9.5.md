# Image Description Toolkit v4.9.5

**Image Description Toolkit (IDT) writes text descriptions of your images, using AI, in
bulk.** 4.9.5 fixes downloading pictures from a web page, and other ImageDescriber commands
that failed when nothing was open yet.

If you already have IDT, ImageDescriber offers this update on its daily check, or from
Help, Check for Updates. Everything new in 4.9.4, 4.9.3, 4.9.2, 4.9.1 and 4.9.0 is below as
well, so this page covers all the recent changes. The downloads are at the end.

---

## What changed in 4.9.5

### Load Images From URL works when nothing is open

- **Saving the new workspace works.** If you opened ImageDescriber and went straight to
  **File → Load Images From URL**, it stopped with "'NoneType' object has no attribute
  'to_dict'" after you accepted the workspace's name
  ([#602](https://github.com/TheIdeaPlace/Image-Description-Toolkit/issues/602)).
- **Save and Save As** gave the same error with nothing open. **Extract Video Frames** and
  **Describe Video** did nothing after you chose a video. All four work now.

### Downloads say what went wrong, and can be stopped

- **A page that can't be downloaded says why.** ImageDescriber used to say "Downloaded 0
  images". `idt download` gives the same reason. Some websites, nytimes.com among them,
  refuse programs that download their pages, and IDT can't download from those.
- **Stop works during a download,** in the progress window and from **Process → Stop All
  Processing**. Pictures already downloaded are kept, and aren't processed. Pause isn't
  available during a download.
- **One job at a time.** While pictures are downloading, ImageDescriber doesn't start a batch
  or another download, or open another workspace. Wait for the download to finish, or stop it.

### Embedding a description leaves the picture alone

IDT reads your original pictures but doesn't change them. When you embed descriptions, it
writes them into copies. The one exception is **Embed into original files** in
ImageDescriber's Embed Descriptions window. It is off by default, and asks you to confirm
that it modifies your originals.

- **Only the metadata changes,** in a copy or in an original you chose to embed into. TIFF, PNG
  and WebP pictures used to be saved again when a description was embedded. Animated PNG and
  WebP pictures were cut to one frame, WebP pictures lost some quality, and PNG pictures lost
  their date, orientation, resolution, ratings and keywords. JPEG pictures lost their
  resolution. TIFFs with uncompressed pages of different sizes could be damaged
  ([#608](https://github.com/TheIdeaPlace/Image-Description-Toolkit/issues/608)). Copies made
  with an earlier version aren't repaired; embed again from your originals.
- **An error leaves the picture as it was.** If the disk fills up or a drive is disconnected, the
  picture isn't touched. Before, it could be left empty or cut short.
- **More TIFFs work on Windows:** uncompressed grayscale, RGBA and CMYK ones used to fail.
- **Read-only pictures, such as ones from a CD, can be embedded as copies.** The originals stay as
  they are.

### Blank descriptions

- **`idt describe` no longer saves a blank description.** When a provider answers with no text,
  the picture counts as failed and stays undescribed, so the next run tries it again
  ([#474](https://github.com/TheIdeaPlace/Image-Description-Toolkit/issues/474)). Thanks to
  [qiqi5488](https://github.com/qiqi5488) for the fix.

---

## What changed in 4.9.4

These changes are to the page made by **File → Export HTML Gallery**. Export a gallery again
to get them. Export to a new, empty folder: photos from an older export aren't removed.

### Photos open in a full-screen viewer

- **Card Grid and Lightbox Grid share one viewer.** In Card Grid there was no way to see a
  photo larger ([#592](https://github.com/TheIdeaPlace/Image-Description-Toolkit/issues/592)). In Lightbox Grid the photo got only half the window
  ([#593](https://github.com/TheIdeaPlace/Image-Description-Toolkit/issues/593)).
- **Buttons:** Previous, Next, Full size and Close. The viewer opens on Next. Full size
  opens the photo by itself in a new tab.
- **Keys:** Right Arrow and Left Arrow move, Home and End go to the first and last photo,
  and Escape closes. JAWS and NVDA may use the arrow keys, Home and End themselves; the
  buttons always work. On a phone or tablet, swipe.
- **Each move says one short line:** the photo's number, its folder, and the first sentence
  of its description. It used to read the whole description every time. The full text is
  under the photo when you want it.
- **Closing goes back to the photo you were on,** not the one you started from.
- **Every photo has an address.** Copy the page's address while a photo is open, and it
  ends in something like `#photo-20`. Opening it goes straight to that photo.
- **Every photo is also a link to its full-size file,** in all four styles, so a gallery
  works without JavaScript.

### Alt text says what's in the photo

A photo's alt text is now the first sentence of its description, up to about 150
characters. It was the file name, so a screen reader moving through a gallery read
"DSCN0076.JPG" and the like. The file name is used only when a photo has no description
text ([#594](https://github.com/TheIdeaPlace/Image-Description-Toolkit/issues/594)).

### The page follows your folders

- **Each folder is a section,** with its name and number of photos as a heading. Contents
  lists the folders, where it used to list every photo. Photos from different events used
  to be mixed together by file name ([#595](https://github.com/TheIdeaPlace/Image-Description-Toolkit/issues/595)).
- **Folders whose names start with a year come first, oldest first.** The rest follow in
  order of name.
- **Numbers sort as numbers:** `2.jpg` is before `10.jpg`.
- **The grids have no heading for each photo,** so moving by heading goes from folder to
  folder. Photo Essay and Simple List still have one for each photo, under its folder's.
- **Files keep their names.** The gallery's `images` folder has the same folders as your
  photos, so two photos called `PICT0016.JPG` no longer have to be renamed.

### Frames from a video say so

Frames taken from a video are together under a heading such as "Stills from video
PICT0103.AVI", in time order. Each says where it's from: "Still from video PICT0103.AVI, 235
seconds in" ([#596](https://github.com/TheIdeaPlace/Image-Description-Toolkit/issues/596)).

### Large galleries load much faster

- **The two grids load small copies of the photos,** from a new `thumbs` folder. They used
  to load every full-size photo, which for a gallery of 3,021 photos came to about 1.5 GB
  ([#591](https://github.com/TheIdeaPlace/Image-Description-Toolkit/issues/591)).
- **A damaged photo no longer spoils anything.** It's shown as far as it can be read, and the
  export finishes with a warning that names it.
- **Files that are online only in OneDrive** are tried again when a read fails.

### Dates, location and camera

- **The date a photo was taken now shows,** as in "July 4, 2005". The gallery was looking for
  dates, locations and cameras in the wrong place, so for pictures described in current
  versions it showed none of them ([#597](https://github.com/TheIdeaPlace/Image-Description-Toolkit/issues/597)). When the description has no date
  or camera, the photo's own are used.
- **Two choices in the dialog where there was one.** "Include the date each photo was
  taken" is on. "Include location and camera" is off, since a gallery is often published.
- **A location saved inside a photo is still in the gallery's copy of it,** as before,
  whatever you choose here. The copies in `images` are your files unchanged.

### Other gallery fixes

- The link at the bottom of the page goes to this project. It went to another account on
  GitHub ([#598](https://github.com/TheIdeaPlace/Image-Description-Toolkit/issues/598)).
- HEIC and TIFF pictures are converted to JPEG in the gallery. Most browsers can't show
  either.
- Photo Essay shows the whole photo. It used to crop the edges.
- Chats saved in a workspace no longer give a warning for each one.
- Small gray text has more contrast.

### Claude Opus 5.6 and Claude Sonnet 5.6

Both are in the Claude (API key) model list, as the recommended Opus and Sonnet. They cost
the same as the 5.5 models, and `idt stats` and ImageDescriber's cost estimates price them.
Haiku 5.5 is still the default. Opus 5.5 and Sonnet 5.5 are still in the list.

## What changed in 4.9.3

### Codex: OpenAI's models on your ChatGPT subscription

Codex is a new provider. It describes pictures with OpenAI's models through the Codex CLI,
and the requests count against your ChatGPT plan, not an API account.

- **Set up:** install the Codex CLI, run `codex login` and sign in with your ChatGPT
  account.
- **Command line:** `idt describe <folder> --provider codex`. Add `--model` to choose a
  model; without it, Codex's default is used. `idt models --provider codex` says whether
  Codex is ready and lists its models.
- **ImageDescriber:** choose "OpenAI (ChatGPT plan, via Codex)" in the provider list. It's
  there when the Codex CLI is installed. Refresh AI Models updates its model list.
  Configure has its thinking and effort settings on the Generation tab.
- **The model list comes from Codex itself,** so new models appear without an IDT update.
  Only models that take pictures are listed.
- **Billing stays on the subscription.** Before every picture, IDT checks that Codex is
  signed in with ChatGPT, and it refuses an API-key sign-in. OpenAI and Codex API keys in
  the environment aren't passed to Codex, and your own Codex settings file isn't used, so
  a different model provider set there can't take over. If a run turns out to be using the
  OpenAI API, it's stopped at once, and `idt describe` stops the whole run.
- **Codex describes only.** It isn't offered for chat, and its answer arrives whole, not
  word by word.

### Provider lists say what each provider is and bills

Each company's cloud models come two ways: billed to an API key, or to a subscription you
already have. The provider lists in ImageDescriber and IDT Chat now say which:

- OpenAI (API key)
- OpenAI (ChatGPT plan, via Codex)
- Claude (API key)
- Claude (Claude plan, via Claude Code)

They used to read OpenAI, Codex, Claude and Claude Code. Ollama, Apple Intelligence,
Windows AI and MLX keep their names. Your saved settings and workspaces aren't affected,
and the command line's `--provider` names (`openai`, `codex`, `claude`, `claude-code`)
are unchanged
([#578](https://github.com/TheIdeaPlace/Image-Description-Toolkit/issues/578)).

### Exports agree with each other

- **`idt export --format csv` has one row per description.** Before, it had only each
  picture's active description, while the text and HTML reports had every one
  ([#464](https://github.com/TheIdeaPlace/Image-Description-Toolkit/issues/464)). Two new
  columns, `description_number` and `active`, say which description a row is and whether
  it's the one ImageDescriber shows. Filter `active` to `yes` for one row per picture.
- **Claude has one name everywhere.** `idt describe` recorded it as `anthropic` and
  ImageDescriber as `claude`, so `idt combine` across both listed two providers. New
  descriptions are recorded as `claude`, and the CSV export, `idt combine` and `idt show
  --json` show `claude` for ones saved before.

### `idt combine`: one record per line, and sorting by when the photo was taken

- **TSV has one description per line**
  ([#462](https://github.com/TheIdeaPlace/Image-Description-Toolkit/issues/462)). Line
  breaks and tabs inside a description become spaces, and nothing is put in quotes. A
  multi-line description used to spread one record over several lines, so `idt combine
  <folder> --format tsv | sort` mixed records up. CSV is unchanged.
- **`--sort date` sorts by when each photo was taken,** oldest first, with undated photos
  last ([#463](https://github.com/TheIdeaPlace/Image-Description-Toolkit/issues/463)). It
  used to sort by the place name `--geocode` added, else by when the description was made.
  A new last column, `photo_date`, shows the date it sorts by.
- **Output to the screen ends each line once.** On Windows each line had an extra carriage
  return.

### The date a photo was taken is read from the right place

`idt describe`, and ImageDescriber when it describes a picture, now read the EXIF
DateTimeOriginal and DateTimeDigitized fields. They're kept in a part of a photo's EXIF
data that IDT didn't look in, so IDT fell back to DateTime, which photo editors change
whenever they save, or to the file's date. An edited photo could get the date it was
edited: in the Date row of HTML reports, in the date recorded with each description, and in
`idt combine --sort date`. Pictures described before this keep the date recorded then.

- The lens is in that part too, so HTML reports now have a Lens row for photos whose EXIF
  names one.

### Costs, prices and keys

- **Prices come from one shared table,** also used by The Chat Place. `idt stats`,
  ImageDescriber's cost meter and Test Key all use it.
- **gpt-5.6-sol is charged OpenAI's list price,** $5 per million input tokens and $30 per
  million output. Its promotional price of $4 and $20 ended on November 29, 2026, and IDT
  kept using it
  ([#526](https://github.com/TheIdeaPlace/Image-Description-Toolkit/issues/526)).
- **A very small cost reads "less than 0.0001 cents".** It used to read "6e-05 cents",
  which a screen reader says as "6 e minus 05 cents"
  ([#556](https://github.com/TheIdeaPlace/Image-Description-Toolkit/issues/556)). Other
  costs read as before, for example "0.096 cents", "2.1 cents" and "$1.24".
- **API keys are found and kept by the same shared code,** in the same order as before: the
  environment, then the system's credential store, then the settings file, then old key
  files. Keys you saved before stay where they are. Nothing has to be entered again.
- **On a Mac,** a key you save no longer appears on a command line while it's being saved,
  where another program could see it. It's kept in the Keychain as before.
- **On Linux,** keys are saved to the Secret Service when `secret-tool` is installed and a
  keyring is running. Without them, for example over SSH or in WSL, they're saved in the
  settings file, as before.
- **Spaces and line breaks inside a pasted key are taken out** before it's saved. No
  provider's key has them, and on a Mac the Keychain refused a key with one.
- **A refused key is reported.** When the credential store refuses a key, for example a
  locked keyring, IDT Chat and Configure now say the key wasn't saved. They used to save it
  in the settings file instead and report success, while the old stored key still took
  priority
  ([#562](https://github.com/TheIdeaPlace/Image-Description-Toolkit/issues/562)).

### Claude Code: install the native version

- IDT now finds `claude` and checks its sign-in through the same shared code The Chat
  Place uses. The lookup skips `.cmd` shims and finds Homebrew installs when IDT is started
  from the Finder.
- **An older npm install of Claude Code no longer works:** a `claude.cmd` with no native
  program behind it on Windows, or a Node-script `claude` on a Mac or Linux. Install the
  native version, then run `claude auth login`. `idt models` and `idt describe` say when
  this is the problem.

  On Windows, in PowerShell:

  ```
  irm https://claude.ai/install.ps1 | iex
  ```

  On a Mac or Linux:

  ```
  curl -fsSL https://claude.ai/install.sh | bash
  ```

- Claude Code's environment is cleaned more thoroughly: Bedrock, Vertex and Foundry
  settings, and variables a host Claude Code session injects, are no longer passed on.
- A run that Claude Code reports is about to use an API key, or a
  `CLAUDE_CODE_OAUTH_TOKEN`, rather than a claude.ai sign-in, stops as soon as Claude Code
  says so. Claude Code reports this only after it has the request, so that one request may
  already have gone. `idt describe` then stops the whole run.

### ImageDescriber: the copy choice in Processing Options works for a new workspace

Processing a workspace that hasn't been saved now opens Processing Options first, then asks
where to save the workspace. It used to ask where to save first, and a workspace's copy
mode is set when it is first saved, so "Copy original images into the workspace" did
nothing for the workspace being processed
([#569](https://github.com/TheIdeaPlace/Image-Description-Toolkit/issues/569)). This
applies to Process Undescribed Images, Redescribe All Images and processing a selected
folder.

### `idt describe --showgui` says which options it can't use

([#468](https://github.com/TheIdeaPlace/Image-Description-Toolkit/issues/468))

- `--showgui` takes only `--provider`, `--model`, `--prompt`, `--geocode` or
  `--no-geocode`, `--copy-originals` or `--no-copy-originals`, and `--quiet`. Any other
  option given with it, such as `--limit`, `--prompt-text`, `--temperature` or
  `--workspace`, used to be dropped without a word. Now the command stops before
  ImageDescriber opens, names the options to leave out, and exits with code 2.
- `--showgui` with `--stdin`, or with `-` as the folder, used to read picture paths from
  standard input and describe them in the console, ignoring `--showgui`. It now stops the
  same way.
- `--showgui --provider claude` without `--model`, on a folder not described before, gave
  ImageDescriber no model, so it used its own default, an Ollama model, and every picture
  failed. It now passes the model `idt describe` would choose for that provider.

### `idt describe --showgui` finds ImageDescriber on a Mac

([#201](https://github.com/TheIdeaPlace/Image-Description-Toolkit/issues/201))

If `idt` was copied to `/usr/local/bin` by `INSTALL_CLI_TO_PATH.sh`, as the user guide
suggests, `--showgui` looked only beside `idt` and said ImageDescriber couldn't be found.
It now also looks in the IDT folder in Applications (the shared one, then your own), and
follows a symlinked `idt`. With no ImageDescriber at all, the error says to install the
full toolkit.

### Command-line fixes

- **`--workspace ./trip` (or `.\trip`) makes the workspace in the current folder.** It used
  to go under the workspace root, as a bare `trip` does. The same goes for the folder
  given to `idt download`. A folder on its own, such as `.`, `./` or `~`, is refused with a
  message. `./` used to crash, and `~` made a workspace beside the home folder
  ([#459](https://github.com/TheIdeaPlace/Image-Description-Toolkit/issues/459)).
- **`idt describe -` names the workspace for the folder the pictures share.** Pictures in
  `photos\a` and `photos\ab` used to make a workspace called `a`, and pictures on two
  drives made it hang. It now also takes `--limit`, which counts pictures still to describe
  as in folder mode, `--embed` and `--show-descriptions`, which it ignored before. With
  `--quiet`, the embed summary goes to stderr so the piped output stays tab-separated
  ([#458](https://github.com/TheIdeaPlace/Image-Description-Toolkit/issues/458)).
- **`idt watch --quiet` sends each line as soon as a picture is described.** Piped to
  another program, nothing arrived until 8 KB had built up
  ([#461](https://github.com/TheIdeaPlace/Image-Description-Toolkit/issues/461)).
- **`idt models` with Ollama not running or not installed says so, and how to fix it.** It
  used to say "ollama (0 models available)"
  ([#466](https://github.com/TheIdeaPlace/Image-Description-Toolkit/issues/466)).
- **`idt status --all --json` gives each workspace the same fields as `idt status
  --json`:** name, path, total, described, undescribed and sources
  ([#470](https://github.com/TheIdeaPlace/Image-Description-Toolkit/issues/470)).
- **A network location that needs a sign-in, or can't be reached, gets an error in
  words,** ending with the Windows error number. `idt show` on one used to print "[WinError
  1326] The user name or password is incorrect"
  ([#471](https://github.com/TheIdeaPlace/Image-Description-Toolkit/issues/471)).
- **`idt describe` counts missing video frames as frames:** "Missing: 2 originals and 3
  video frames not found on disk — skipping". It used to count every one as a "referenced original"
  ([#473](https://github.com/TheIdeaPlace/Image-Description-Toolkit/issues/473)).
- **`idt chat` starts with your default provider when it can chat,** rather than always
  Ollama. When the default can't chat, such as Windows AI or Codex, it says it's using
  Ollama instead. A reply with no text, such as a thinking model that used the whole
  `--max-tokens` on thinking, is now an error, and `--message` exits 1. `--provider
  Windows-AI` or `--provider codex` says that provider can't chat, rather than listing the
  choices
  ([#472](https://github.com/TheIdeaPlace/Image-Description-Toolkit/issues/472)).

## What changed in 4.9.2

### Windows AI and Apple Intelligence see your photos at full size in ImageDescriber

ImageDescriber used to shrink every HEIC photo, the format iPhones save, to 2048 pixels on
its longer side, and to cut any picture larger than 3.75 MB down to size, before any AI
provider saw it. Those limits are there for the online services. The on-device models take
larger pictures: Windows AI looks at up to 4,096 pixels on a side, and Apple's model sizes
the picture itself. So for them, the shrinking only threw detail away.

It also meant ImageDescriber and the `idt` command line sent different pictures for the
same photo, and that can change what you get back. In a batch of 1,804 travel photos and
video frames, Windows' content filter declined 8 photos as the smaller copies, and described
all 8 at full size
([#530](https://github.com/TheIdeaPlace/Image-Description-Toolkit/issues/530)).

- With Windows AI or Apple Intelligence, ImageDescriber now sends the photo the way the
  command line does: a HEIC is converted to a full-size JPEG. A picture is made smaller
  only when it's too big to send: over 4 MB for Windows AI, over 10 MB for Apple, and then
  to 4,096 pixels on its longer side.
- No temporary copy of the photo is written for these two providers.
- Every other provider works as before.

Windows' content filter still declines some pictures at any size. See Known limitations.

### Apple Intelligence gets iPhone photos in their original format

IDT used to convert every HEIC photo to a JPEG before sending it to any provider, which
loses a little detail each time. macOS reads HEIC itself, and Apple's model takes it
directly. So with Apple Intelligence, in ImageDescriber and on the command line, a HEIC now
goes to the model as it is
([#532](https://github.com/TheIdeaPlace/Image-Description-Toolkit/issues/532)).

- About a third of iPhone photos are stored turned on their side or upside down, with a
  note saying which way up to show them. Apple's model ignores that note, so those photos
  are still converted, and the conversion turns them the right way up. Only photos stored
  upright go as they are.
- A HEIC larger than 10 MB is still made smaller first, as a JPEG.
- A file named .heic that isn't really HEIC, such as a renamed JPEG, is converted as before.
- If Apple's model can't read a picture, IDT says so in a sentence ("Apple Intelligence
  couldn't read this picture") and carries on with the rest of the batch.
- IDT still keeps a JPEG copy in the workspace for the HTML report and the viewer.
- Windows AI and the online providers still get a JPEG. Windows can read HEIC only with
  extensions that not every PC has.

### Photos turned on their side reach Apple Intelligence the right way up

A JPEG from a phone or camera is often stored on its side, with a tag saying to turn it
when it's shown. Apple's model ignores that tag, so with Apple Intelligence those photos
were described on their side, in every earlier version. IDT now turns them upright before
sending them, in ImageDescriber and on the command line.

### Two smaller fixes to how pictures are sent

- **Apple Intelligence:** a picture over 10 MB is scaled down before it's sent, in
  ImageDescriber and on the command line. Apple's model server drops a request that's too
  large, and IDT then reported "Try fewer or smaller images" for a single picture.
- **TIFFs with a rotation set:** a scanned or camera TIFF whose EXIF says to rotate it is
  now turned upright before it's sent to any provider. It used to reach the model on its
  side.

### Other fixes

- **Processing Options shows everything on screen.** The window was a fixed size, so on the
  AI Model tab the Prompt style list and the custom prompt box sat below its edge. Pressing
  Tab still reached them, but you couldn't see where focus had gone. The window now sizes
  itself to fit. On a screen too small for it, each tab scrolls, and moving to a control
  brings it into view.
- **The Save Workspace Bundle message says where the bundle goes.** It used to say the
  bundle would be created next to your images. It's saved in the folder you choose next,
  which starts in your workspace folder (the idt folder in Documents, unless you've changed
  it), and the message now names that folder.
- **Saving never writes into another workspace.** If you saved a new workspace under the
  name of one that already existed, for example by pressing Enter at each prompt on a
  folder you'd described before, its descriptions for the same pictures were replaced
  without a word. Now ImageDescriber says the name is taken and asks "Save this one under
  a different name?". Yes, the default, offers a free name such as "Trip photos (2)";
  Cancel or Escape saves nothing. To combine pictures into one workspace, open it and use
  Load Directory with "Add to existing workspace". The automatic save after a batch also
  takes the next free name. Loading a folder over an open workspace starts a new, unsaved
  one, so its pictures are never saved into the workspace you had open.
- **`idt describe --showgui` picks up where it left off.** Run it again on a folder it has
  described before, and ImageDescriber opens that folder's workspace and continues it, as
  `idt describe` does. Before, it started a new workspace and described everything again.
  It adds pictures new to the folder, subfolders included, and uses the workspace's
  provider, model and prompt unless you give others. Before, it used ImageDescriber's
  default model, which might not be installed. On a folder with no workspace yet, it now
  describes the subfolders too, as `idt describe` always has.
  - Limits: if that workspace keeps copies of your pictures, pictures added to the folder
    since the last run aren't picked up yet (#542). A custom prompt you typed isn't carried
    on; give it again.
- **Workspaces saved in ImageDescriber remember what described them.** `idt describe` on a
  workspace described in ImageDescriber now carries on with the same provider, model and
  prompt, as it does for one it described itself. Before, it used the configured default.
  MLX runs only in ImageDescriber, so `idt describe` carries on with the last provider in
  the workspace it can run. If there's none, because everything was described with MLX or
  typed by hand, it uses your configured default.
- **Geocoding is carried on too.** If a workspace was described with place names, `idt
  describe` and `idt describe --showgui` add them for new pictures as well. Give
  `--geocode` or the new `--no-geocode` to choose for one run. Without either, `--showgui`
  uses ImageDescriber's own Geocode setting on a new folder, and on a workspace saved by an
  earlier version, which didn't record it. It no longer turns that setting off.
- **No stray space before descriptions.** Some models, moondream among them, start their
  answer with a space, which was kept and read before every description without a place
  name.
- **Cancelling or failing to save no longer closes ImageDescriber.** If you chose Yes at
  "Save before closing?" and then cancelled the save window, or the save failed,
  ImageDescriber closed anyway and the unsaved work was lost. Now it stays open. The same
  goes for opening a workspace, starting a new one, or starting a chat with unsaved changes.
- **A failed save says why in plain words, and focus comes back.** For example: "Couldn't
  save Trip.idtw. Windows denied access to the workspace folder; check it isn't
  read-only." It used to show Python's error text. After you close the message, focus
  returns where it was. Before, it was left on the window frame, where Tab did nothing
  until you switched away and back.
- **Processing Options: Alt+G and Alt+I open its tabs.** Alt+G opens General and Alt+I
  opens AI Model, with focus on the tab's first control. Screen readers announced tab keys
  before, but pressing them did nothing, and the AI Model tab's was Alt+A, which Apply also
  uses. Apply no longer shows an "Applied" message, as Windows' own Apply buttons don't.
- **Apply can turn geocoding off.** Unchecking Geocode and pressing Apply or OK now keeps
  it off for the rest of the session. Before, the box came back checked the next time
  Processing Options opened.
- **NVDA announces the end of a batch too.** When every picture in a batch is described,
  focus moves to the batch window's "Batch Complete!" line, and both JAWS and NVDA read it.
  In 4.9.1 NVDA said nothing, because focus was already in that list. Close is now the
  default button, so Enter closes the finished window, as Escape already did.
- **Process Current Image names the real workspace folder** in its message before the save
  window, as the other processing commands already did. It used to say the workspace goes
  in `~/Documents/idt` even if you'd chosen another folder. That message now has a Cancel
  button too, so Escape backs out, as No does. Before, Escape did nothing there.
- **Help, About can be read with a screen reader.** It's now a read-only text box you can
  arrow through, labelled About ImageDescriber. Before, JAWS read only the name and version,
  and NVDA a few cut-off words. It also lists every provider: Ollama, OpenAI, Claude, Claude
  Code, Apple Intelligence, Windows AI and MLX.
- **The installer's log is accurate about Windows AI.** On a PC that can't use Windows AI,
  it used to log "Windows AI set up" anyway. It now logs that the PC can't use it.
- **Updated libraries:** pillow-heif 1.9.0, which IDT uses to read HEIC photos, and newer
  versions of the OpenAI and Anthropic libraries.

## What changed in 4.9.1

### The end of a batch is announced

When a batch finishes with nothing failed, focus goes to the batch window's summary, so
your screen reader says "Batch Complete" and how many pictures were described. Before, focus
went straight back to the main window and the finished batch window stayed behind it,
unheard
([#409](https://github.com/TheIdeaPlace/Image-Description-Toolkit/issues/409)).

- Press Escape, or Close, or Alt+F4, to close the finished batch window. Focus goes back to
  the image tree, or to the description list in Viewer mode. Escape did nothing on a
  finished batch window before.
- A batch that fails or stops still shows its message, as before.
- If you hid the batch window, or you were working in another window such as the chat
  window when the batch finished, focus stays where you are, and the status bar says "Batch
  complete".


### After opening a workspace, focus is on the image tree

After File, Open Workspace (Ctrl+O), focus now lands on the image tree, or on the
description list in Viewer mode, the same as every other way of filling the list. Before,
it stayed wherever the Open dialog left it, so a screen reader said nothing about the
workspace you had just opened
([#493](https://github.com/TheIdeaPlace/Image-Description-Toolkit/issues/493)).

### The HTML Gallery dialog opens on the style choice

File, Export HTML Gallery (Ctrl+Shift+H) used to open by reading all four style
descriptions in a row, before anything you could act on. Now it opens on the selected style,
and each style's description is read when you arrow to it. On screen, one line under the
styles shows the selected style's description
([#428](https://github.com/TheIdeaPlace/Image-Description-Toolkit/issues/428)).

### Markdown in descriptions reads properly in HTML

Some models format their descriptions with Markdown. Claude Opus is the most frequent:
in one test it formatted 9 of 13 descriptions, with bold labels such as
"**Surroundings:**", bulleted lists and numbered lists. The HTML report, ImageDescriber's
Export Descriptions to HTML, and all four gallery styles showed that as typed, so a screen
reader read "number sign number sign Setting" and "star star"
([#465](https://github.com/TheIdeaPlace/Image-Description-Toolkit/issues/465)).

- Bold and italic now show as bold and italic, and lists as real lists, which a screen
  reader announces with their item counts.
- A Markdown heading becomes a bold line, not a web page heading, so the page's own
  headings (one for each picture) stay the way to move through it.
- Anything in a description that looks like web page code is still shown as plain text,
  never run.
- Not changed yet: the Viewer, the description list and text exports still show Markdown
  as typed. That's planned for a future release.

### OpenAI's December shutdowns

OpenAI turns off GPT-5, GPT-5 mini, GPT-5 nano, GPT-5 pro, o3 and o3-pro on 12/11/2026.

- GPT-5, GPT-5 mini, GPT-5 nano and o3 are no longer in the OpenAI model list in
  ImageDescriber, Configure and `idt models`. GPT-5 pro and o3-pro were never offered.
- Workspaces described with them still show the model's name, and `idt stats` still prices
  those descriptions.
- If one of them is still chosen in your settings, describing a picture now fails with
  "OpenAI has shut down GPT-5 Mini. Choose another OpenAI model, such as GPT-6 Luna."
  Before, OpenAI's message said only that the model doesn't exist.
- The default OpenAI model, GPT-6 Luna, isn't affected.

### A photo Apple Intelligence declines is tried again

Apple Intelligence declines some ordinary photos on its safety guardrails: in an
11,559-photo iPhone library, 9 were declined, among them battleship deck guns, a museum
exhibit, mounted antlers and two street scenes. When that happens, IDT now asks again with
the **technical** prompt style, then **artistic**, keeping the photo's location. In a retry,
those two styles described every one of the 9.

- The description records the style that actually wrote it, and the run log says so, for
  example "narrative refused; used technical".
- A prompt you wrote yourself is never swapped for a built-in one.
- This works in ImageDescriber and in the `idt` command line.

### A workspace in OneDrive no longer loses its settings

- At the end of a 29-hour batch in a workspace kept in OneDrive, the workspace's settings
  were replaced with the defaults (Ollama and the detailed prompt), as if it had just been
  created. Every description was kept. A cloud-synced folder can hide a file for a moment
  while it syncs, and IDT took the missing settings file to mean there was no workspace
  there. IDT now waits for the file to come back, and if it doesn't, it reports the problem
  and leaves the workspace unchanged.
- A run's log, in the workspace's `logs` folder, kept nothing after its third hour, though
  the run went on for 26 more. Each line is now written to whatever file is there at the
  time, so a file that OneDrive replaces no longer swallows the rest of the run.

---

## Known limitations

- **A gallery is one web page, however many photos it has.** Thousands of photos with long
  descriptions make a page of several megabytes.
- **A chat reply in ImageDescriber isn't read as it arrives**
  ([#410](https://github.com/TheIdeaPlace/Image-Description-Toolkit/issues/410), and
  [#439](https://github.com/TheIdeaPlace/Image-Description-Toolkit/issues/439) for IDT
  Chat with NVDA). The reply is in the conversation list. The end of a batch is now
  announced; chat replies are still being worked on.
- **In Configure, Ctrl+Tab can read a tab's first setting twice** with NVDA
  ([#422](https://github.com/TheIdeaPlace/Image-Description-Toolkit/issues/422)). Planned
  for a later release.
- **Markdown still shows as typed in the Viewer, the description list and text exports.**
  It's fixed in HTML exports; the rest is planned for a future release.
- **A Claude API key that isn't assigned to a workspace is refused by Anthropic** with a
  message asking for an `anthropic-workspace-id` header, which IDT has no setting for.
  Use a key assigned to a workspace (the Claude Console's default for new keys).
- **macOS builds are Apple Silicon only.** No Intel Mac build is published. Intel
  users can run from source.
- **Work done before v4.5 isn't converted automatically.** Older `wf_…` output
  folders still open in the desktop app: **File → Open Workflow Result (Viewer
  Mode)…** to read one as it is, or **File → Import Workflow (to Workspace)…** to
  bring its descriptions into a `.idtw` bundle.
- **`idt guideme` needs a terminal it can read from.** Run from a script or a pipe,
  it exits immediately with `Error: EOF when reading a line`. Use `idt describe` in
  scripts.
- **A brand-new model's cost and context window are unknown to IDT** until a later
  release records them. It is still usable; `idt stats` may show no cost estimate for
  it, and long conversations are trimmed conservatively.
- **Claude Code from an older npm install no longer works.** Install the native version
  and run `claude auth login`; see "Claude Code: install the native version" above.
- **Apple Intelligence declines some images.** Not a fault. IDT now tries the technical
  and artistic prompt styles itself; if both are declined too, try another provider.
- **Apple Intelligence holds about 4,096 tokens.** Fine for describing images; short
  for chat. IDT tells you when a conversation has outgrown it.
- **Apple Intelligence needs a one-time `sudo fm license`** run by an administrator.
  It applies to everyone who uses that Mac, and no application can do it for you.
- **Windows AI needs a Copilot+ PC** (one with an NPU) and Windows 11 24H2 or later,
  and IDT installed with the installer. It takes no prompt and can't chat.
- **Codex describes pictures only.** It can't chat, and its answer arrives whole rather
  than word by word. It needs the Codex CLI installed and a ChatGPT sign-in (`codex
  login`); IDT refuses an API-key sign-in.
- **Windows AI declines some pictures**: mostly-text ones, and some its content
  filter stops. Not worth retrying with Windows AI; another provider (or OCR, for
  text) will do.
- **Windows AI can stop responding partway through a very long batch.** It happened
  twice, after hours of describing: every picture then failed, or waited three minutes
  and timed out. The model runs inside Windows, not in IDT, so IDT can't restart it.
  The run now stops after 10 different pictures or videos in a row fail, which is at
  most about 30 pictures, since only 3 frames of each video are tried. Restarting the
  PC cleared it, after which the run carried on from where it stopped.
- Local models are slower than cloud ones, sometimes much slower, depending on your
  hardware.
- **On a Mac, `idt describe --showgui` looks for ImageDescriber in the IDT folder in
  Applications.** This was new in 4.9.3 and hasn't yet been tried on a real Mac
  ([#201](https://github.com/TheIdeaPlace/Image-Description-Toolkit/issues/201)). If
  ImageDescriber isn't found, open it from Applications and load the folder there.

---

## What changed in 4.9.0

IDT now controls how it asks each AI model for text: how long an answer may be, how much
the model thinks first, and, where a model allows it, temperature and similar settings.
You can leave all of it alone. Every setting starts on **Automatic**, which means IDT's
own choice for the provider and model you picked. The changes below fix problems that came
from IDT not doing this consistently, and add controls for people who want them.

### A cost meter while you describe

ImageDescriber's batch window now shows what a run is costing as it goes, like a taxi
meter. Three new rows sit at the top of the Token Usage section:

- **Estimated Cost So Far.**
- **Average Cost per Image.** Any amount under a dollar is given in cents, such as
  "0.096 cents" or "62 cents", so the rows can be compared by ear; from a dollar up it's
  dollars and cents. Test Key gives its cost the same way.
- **Projected Batch Cost,** an estimate of what the whole run will come to. For a resumed
  batch it covers the part being resumed.

Two more rows give you something to notice when you look in on a long run: **Largest
Token Use**, the picture that took the most tokens so far, and **Most Expensive
Picture**, the one that cost the most, each followed by its description. They aren't
always the same picture, since a model's answer costs more per token than what it's sent.

Only the batch's own pictures count: a picture you describe with P, or a follow-up
question, while a batch runs isn't added to it. Each picture's cost, with the running
total and average, is also written to the workspace's run log (in its `logs` folder), so
you can check the window against it.

These use the providers' list prices, the same ones `idt stats` uses. For a model that
doesn't charge per token, the row says so instead: "no charge (runs on your computer)",
or "covered by your Ollama plan" or "your Claude plan".

### Claude's newest models, and Haiku 5.5 as the default

- **Claude Haiku 5.5, Sonnet 5.5, Opus 5.5 and Fable 5.2 are in the model lists,** even
  before IDT has asked Anthropic for the current list, and without a network connection.
- **Haiku 5.5 is the new default Claude model.** With the Detailed prompt it cost about
  $1 per 1,000 pictures, against about $13 for Sonnet 5.5, $30 for Opus 5.5 and $55 for
  Fable 5.2. Its descriptions held up well against the more expensive models. Choose
  another model in Configure, or with `--model`, when a picture needs more.
  If you've already chosen a Claude model, IDT keeps using it.
- **Long Claude chats stay affordable.** Claude models now accept far longer
  conversations, but every turn re-sends the whole conversation, so IDT still drops the
  oldest turns once a chat reaches about 160,000 tokens.
- **`idt stats` prices every Claude model correctly.** It showed no cost for the 5.x
  models and charged Opus 4.8 three times its real price.
- **`idt stats` counts every description, not just each picture's latest.**
  - **Pictures described more than once:** describe the same pictures with two models and both runs are counted, since both were paid for. Before, only the latest showed. On one workspace described with Haiku 5.5 and then Haiku 4.5, it showed $1.19 where $1.55 had been spent.
  - **Whole-video descriptions** are counted too.
  - **OpenAI models have current prices.**
  - **Models that don't charge per token** say why instead of showing a price: "no charge" for models on your computer, "Ollama plan" or "your plan".
  - **Missing token counts:** when some descriptions have none, the cost reads "at least".
- **`idt stats` now counts the input for pictures described in ImageDescriber.**
  ImageDescriber didn't save those token counts where `idt stats` reads them, so the
  cost it showed covered only the output. On one real workspace of 6,800 pictures it
  showed $10 where the true figure was $21. Workspaces you already have now report
  correctly, with nothing to redo.

### OpenAI's current models, and GPT-6 Luna as the default

- **The OpenAI model list is current.** It stopped at GPT-5.2. It now has the GPT-6
  family (GPT-6 Luna, GPT-6.1 Terra, GPT-6.2 Sol, GPT-6.2 Astra and the others), GPT-5.6
  Luna, Terra and Sol, GPT-5.5, and GPT-5.4 and GPT-5.4 mini, even before IDT has asked
  OpenAI for the current list. Older models OpenAI still runs, such as `gpt-5.2`
  and `gpt-4o`, are still offered. (`gpt-5-mini` and `o3` were too, until 4.9.1 retired them
  ahead of OpenAI's 12/11/2026 shutdown.)
- **GPT-6 Luna is the new default OpenAI model.** It is the cheapest of OpenAI's current
  models, at $0.10 per million input tokens and $0.50 per million output, the same price as
  Claude Haiku 5.5. In a short test with the Detailed prompt it came to about 15 cents
  per 1,000 pictures. Choose another model in Configure, or with `--model`, when a
  picture needs more.
- **Models OpenAI has shut down are no longer offered:** `o1`, `o4-mini` and
  `gpt-4.1-nano`. Workspaces described with them still show the model's name, and
  `idt stats` still prices those descriptions.
- **`idt stats` and the cost meter have a price for every OpenAI model offered.**

### The command line follows ImageDescriber's settings

- **`idt describe` and the other describing commands use the default provider and
  prompt style chosen in ImageDescriber's Configure.** Before, a settings file the
  command line saved on its own (ImageDescriber's update check saved it too) froze in
  the defaults of the day it was first written, so later choices in Configure never
  reached the command line. A new workspace uses Configure's default prompt style
  (`narrative` as shipped). Configure's default model is its Ollama model, so it is used
  only with Ollama; Claude and OpenAI use their own defaults.
- **A default set with `idt config --set` overrides Configure's,** for the command line
  only. `idt config` says where each default comes from: "set with idt config" or "from
  Configure". `--set` checks a provider or prompt name before saving it and accepts any
  capitalization, so a typo is refused instead of breaking every later run.
- **Exit codes tell a script how a run went.** `idt describe`, `idt download
  --describe`, `idt video` and `idt watch` exit with:
  - **0** when every picture tried was described, or there was nothing to describe;
  - **1** when nothing was described and at least one picture failed, or the run
    couldn't start (no API key, say, or the provider can't be reached);
  - **2** when an option was wrong, and nothing was run;
  - **3** when some pictures were described and some failed.

  Before, they exited 0 even when every picture failed. Each command's `--help` lists
  the codes.

### Configure → API Keys: add a key for the provider you're on, and test it

- **One button adds or replaces the selected provider's key.** It says **Add Key** when
  that provider has no key and **Replace Key** when it has one, and the box it opens is
  for that provider only, with no provider list to choose from first. Paste the key and
  press Enter: Enter now presses OK, where before it did nothing.
- **New: Test Key (Alt+T).** It checks that the selected provider's key works by sending
  one tiny request: for Claude and OpenAI, a one-word question to the provider's
  cheapest model, which costs a small fraction of a cent on your account; for the Ollama
  web search key, one web search. The answer appears in a **Test result** box: "Your
  Claude key works. That test cost 0.00038 cents.", or, when it fails, a short reason
  first (the key wasn't accepted, the account is out of credit, the provider is
  overloaded, IDT couldn't reach it), then what to do, then the provider's own message.
- **Replace Key now warns when an environment variable outranks the key you just
  saved,** as Delete already did.

### Descriptions with Ollama thinking models are faster and no longer come back blank

- **Thinking is off for descriptions by default.** Models that reason before they answer
  (the `qwen3-vl` thinking tags, for example) used to reason at length on every picture,
  and the reasoning was thrown away: 60 to 75 percent of what a thinking model produced,
  in measurements on a MacBook Pro M5 Pro. IDT now asks Ollama not to think when it
  describes a picture.
- **Some models think anyway.** None of the `qwen3-vl` thinking tags (2B, 8B and 32B were
  tried) stopped when asked. For those, use the model's `-instruct` tag, such as
  `qwen3-vl:8b-instruct` instead of `qwen3-vl:8b`. When a model keeps thinking after it
  was asked not to, IDT says so once in the run log and suggests the `-instruct` tag.
- **A description that is all reasoning is no longer saved as blank.** In one run,
  `qwen3-vl:2b` produced 13,000 characters of reasoning and no description. IDT now
  tries such a picture once more, and if it is empty again, reports it as a failure.
- **Reasoning never appears in a description.** `<think>` text is removed.
- **The run log records what happened.** Per picture, it notes hidden reasoning and
  descriptions that were cut off at the length limit, plus any setting a provider
  couldn't use.
- **Ollama model pickers in ImageDescriber** mark thinking models "(thinks, slower)",
  and the model description names the installed `-instruct` version when there is one.

### New: Generation settings

- **Tools → Configure Settings → Generation** in ImageDescriber is a new tab with
  per-provider settings. Each provider lists only what it can use:
  - Ollama: thinking, temperature, top p, top k, repeat penalty, output limit.
  - OpenAI: thinking, effort, temperature, top p, output limit.
  - Claude and Claude Code: thinking, effort, output limit.
  - Apple Intelligence and MLX: shown only on a Mac (Apple Intelligence: temperature,
    output limit; MLX: output limit).
- **The command line uses the same saved settings.** `idt describe`, `idt download`,
  `idt video` and `idt watch` take `--think`, `--no-think`, `--temperature` and
  `--max-tokens`, which override the saved settings for that run. `idt guideme` uses the
  saved settings and takes no options:

```
idt describe C:\Photos --provider ollama --model qwen3-vl:8b-instruct --max-tokens 800
```

- A setting a provider or model can't take is skipped, and the run log says so. If a
  model rejects an optional setting, IDT drops it and sends the request again, and
  remembers that for the model.
- **Thinking menus in both chat windows.** IDT Chat has **Chat → Thinking**, and
  ImageDescriber's chat window has **Session → Thinking** (in the Session button's menu),
  each with Automatic, On and Off. Before, a thinking model always thought in these
  windows, with no way to turn it off. The choice now also reaches Claude, OpenAI
  reasoning models and Claude Code, not only Ollama. Claude and OpenAI reasoning models
  can't switch reasoning off, so Off asks for the least they take: low effort for Claude
  and Claude Code, and for OpenAI `none` on GPT-5.1 and later, `minimal` on the original
  GPT-5 models, `low` on the o-series and on GPT-6 Astra, GPT-6.1 Sol, GPT-6.2 Sol and
  GPT-6.2 Astra, which don't take `none`.

### Fixed

- **Cmd+, now opens Settings on the Mac.** In both ImageDescriber and IDT Chat it did
  nothing; Settings was only reachable from the menu.
- **Installing over an app that's still open.** Installing a new version while
  ImageDescriber or IDT Chat was open made the next thing you opened fail with an error
  that had nothing to do with it: opening Settings could say "Operation not permitted"
  for your settings file. Your settings were fine; quitting and reopening fixed it. The
  apps now notice when they've been replaced while open and tell you to quit and reopen.
  Quit both apps before installing.
- **Chats were lost from a workspace that had already been saved.** A chat started, or
  continued, in a saved workspace wasn't written by File → Save, so it was gone the next
  time the workspace was opened. Save now writes chats along with pictures.
- **R, F2, M, F and Z on a folder changed a picture you had moved away from.** With a
  folder selected in the image list, these acted on the last picture you had been on, out
  of sight. Selecting a folder now leaves no picture current: the details say "Folder:
  name, N items", and the single-picture commands say no image is selected. P on a folder
  still describes the pictures in it, and the folder stays selected when the batch ends.
- **The batch summary left out the last picture.** "Last Image Described", the token
  totals and the cost in the finished batch window now include it.
- **Describing with Claude or OpenAI and no API key failed on every picture,** each with
  the provider's own wording ("Could not resolve authentication method"). `idt describe`
  now stops once, before describing anything, and says where to add a key. In
  ImageDescriber the message says "No Claude API key. Add one in Tools, Configure
  Settings, on the API Keys tab." rather than "API key not configured or SDK not
  installed".
- **Claude with no internet connection was reported as a "Server error".** It now says
  "Couldn't connect to Claude. Check your internet connection." The request is still
  retried.
- **The Extract Video Frames dialog ignored the settings saved in Configure.** It always
  opened at 5 seconds and threshold 30, and dropped the start and end times, the minimum
  scene length and the frame limit. It now opens with your saved settings and uses all of
  them. Max frames per video is 50 as shipped; if you empty it, scene detection now has
  no limit, where it used to stop at 50 anyway.
- **The Prompt Editor couldn't save while Ollama wasn't running.** Every save said
  "Failed to save configuration".
- **`idt describe --stdin` was refused** with "the following arguments are required:
  source". It now reads picture paths from standard input on its own, as `idt describe -`
  does.
- **The text export's "Total Images" counted videos and chats,** and chats were listed
  as pictures. It now counts the pictures listed, and chats are left out.
- **Opening a large workspace no longer freezes ImageDescriber.** Opening a workspace reads
  one small file per picture. The first time after starting your computer, a workspace of
  12,906 pictures in a OneDrive folder took a minute and a half to read, and the window
  said "Not Responding" the whole time. The reading now happens in the background, with an
  "Opening workspace" window that counts as it goes; it appears only when an open takes
  more than half a second. Closing that window while it works brings it back, rather than
  leaving no window that answers.
- **No more "Not Responding" after the Process dialog in a large workspace.** Pressing P
  on one picture rebuilt the whole image list when the dialog closed and again when the
  description arrived. In a workspace of 12,906 pictures each rebuild froze ImageDescriber
  for about 10 seconds. Now only that picture's entry is updated, and the list is rebuilt
  only when a picture has to appear or disappear under the View filter or a search.
  Adding a manual description now updates the picture's count in the list, which it
  didn't before.
- **Descriptions no longer remark that they can't confirm the location.** With geocoding
  on, IDT tells the model where a photo was taken. Claude Haiku 5.5 often answered with
  a sentence like "You've provided the location as Madison, Wisconsin, but nothing in
  the photo itself confirms it": in a test run of 4,386 photos, 30% of descriptions had
  one. The line IDT sends is reworded. On the photos that had the remark, it went from
  11 of 24 to none, and descriptions came out about a quarter shorter. ImageDescriber,
  which starts each description with the place, no longer asks the model to name it
  too, so you don't hear it twice.
- **Wide panoramas and very large pictures are described with Claude.** Claude refuses a
  picture with a side over 8,000 pixels. A panorama under the size limit in bytes was
  sent as it was, and failed. Pictures are now scaled to fit, in ImageDescriber, the
  command line and Claude chat attachments. In ImageDescriber, BMP and TIFF pictures sent
  to Claude are converted rather than refused, transparent areas become white rather
  than black, and a phone photo over 3.75 MB is no longer sent on its side to any
  provider when ImageDescriber shrinks it.
- **Saving an older description overwrote the newest one.** In ImageDescriber's Editor
  mode, on a picture with two or more descriptions, the editor shows the first one, but
  Save, Copy Description, Copy Image + Description, Edit Description and Delete
  Description all acted on the newest. So editing the description on screen and
  pressing Save replaced the newest description with it, and that text was lost. They
  now act on the description shown.
- **Save stored the details shown under a description as part of it.** The editor shows
  the provider, model, prompt and date under the description; Save kept them in the
  description's text, so they went into exports and embedded metadata, and a second copy
  appeared next time. Save now leaves them out. If you edited the details themselves,
  Save says so and asks you to undo that change or delete the details, rather than
  guess. With no description yet, the editor shows a video's details, and Save no longer
  stores those as its description.
- **In Viewer mode, the Descriptions menu acted on a picture you couldn't see.** It used
  the picture selected in Editor mode, which is hidden in Viewer mode. Copy Description
  said "No description to copy" while a description was on screen, and Edit, Delete,
  Process, Rename, Auto Rename, Play Video, Add Manual Description and Ask Followup
  Question would have acted on the hidden picture. Now the copy commands copy the
  description and picture selected in the Viewer, and the others say they are done in
  Editor mode, how to switch, and which picture to select there. For a video
  description, Copy Image copies its first frame.
- **`idt describe` couldn't continue a workspace described with Claude in
  ImageDescriber.** It stopped with "Unknown provider: 'claude'". It now carries on.
- **`--provider anthropic` or `--provider openai` without `--model` sent another
  provider's model,** the Ollama default or the workspace's last Ollama model, and
  every picture failed. A saved model is now used only with its own provider; otherwise
  the provider's own default is used, and the run's header names the model.
- **A misspelled `--prompt` was accepted without a word,** the default prompt's text
  sent, and the misspelling saved as the workspace's prompt. Prompt names now match
  whatever their capitalization, and an unknown `--prompt` stops the run with the list of
  prompt names (exit code 2). An unknown name saved in a workspace or the settings gets
  a warning, and the default prompt is used. Configure offered "Simple" with a capital
  S, which matched no prompt; it offers "simple" now.
- **On Windows, video frames went missing when the workspace's path had letters outside
  plain English,** such as a user folder named `José`: every frame was lost without a
  word. Frames are written there now, in the command line and ImageDescriber, and a
  frame that can't be written is an error rather than silently missing: `idt describe`
  reports the video and counts it as a failure.
- **`idt download --describe --embed` crashed at the end** with a Python error, after
  it had done the work.
- **`idt show <picture>` couldn't find a picture in a subfolder** of the folder that was
  described. It finds it now, and matches on the picture's full path, so a picture with
  the same name in another folder isn't shown instead.
- **ImageDescriber showed "Prompt: custom" for descriptions the command line made with a
  named prompt style.** It shows the style's name. A description only shows "custom"
  when it was made with a prompt of your own, or with a style whose text has since been
  changed.
- **`idt guideme` said a key saved in Configure wasn't set,** and offered "No" as the
  default answer. It finds keys the same way `idt describe` does.
- **The message after a batch with failures named a menu item that doesn't exist,**
  "Process > Describe All Undescribed". It names **Process > Process Undescribed Images
  (Entire Workspace)**.
- **Settings changed in Configure now take effect on an installed Windows copy.** They
  were saved to your settings folder, but processing and the command line read the copy
  installed beside the app first, so nothing you changed in Configure was used, including
  everything on the new Generation tab. Your saved settings now come first; anything they
  don't cover comes from the installed defaults. If you saved settings in Configure in an
  earlier version, they take effect now. One exception: a saved default model of
  `moondream`, IDT's default before June 2026, gives way to the current default once. The
  Prompt Editor and File → Import Configuration save to the same place, and Export
  Configuration exports the settings in use.
- **Thinking On no longer breaks models that can't think.** Ollama's Thinking setting
  applies to every Ollama model, and with it On, a model that can't think (moondream, for
  one) failed on every picture. On is now sent only to models that can think; the run log
  says when it was left out, and the chat windows tell you when you choose it. With Claude
  Haiku 4.5, which doesn't take the newer kind of thinking, Thinking On now uses a thinking
  budget instead of being dropped.
- **`idt describe` now uses an API key saved in Configure.** It only found keys in the
  `OPENAI_API_KEY` or `ANTHROPIC_API_KEY` environment variables, so OpenAI and Claude runs
  failed with "Missing credentials" for a key saved in Configure.
- **Enter on a Configure settings list opens Change Setting,** as the user guide says.
  Only Space did. And the field in Change Setting is read with the setting's name and its
  range, where it was read as just "Value:".
- **A settings file edited by hand and saved with a byte-order mark** (as Windows
  PowerShell 5 does) was ignored as a whole without a word. It's read now, and a settings
  file that can't be read is reported in the log and left as it is.
- **`ImageDescriber <folder>.idtw`** from a command line opens the workspace; it was
  loaded as a folder of pictures.
- **`idt describe` dropped the tag from the default model,** so `moondream:1.8b` became
  `moondream` and every image failed, and `qwen3-vl:8b-instruct` would have become the
  thinking model `qwen3-vl`. The tag is kept.
- **Closing ImageDescriber or IDT Chat on Windows no longer leaves a "Warning" box
  behind.** After the window closed, a box titled "Warning" said *Failed to remove
  temporary directory*, and each close left another `_MEI` folder in your Temp folder.
  Each Windows app now installs as its `.exe` plus a folder of its libraries, which also
  makes them start faster. Folders left in Temp by earlier versions can be deleted when no
  IDT app is running: they are the `_MEI…` folders in `%TEMP%`.
- **Saving a large workspace after a few new descriptions rewrote every picture.** With a
  12,911-picture library, adding two descriptions and pressing Save processed all 12,911.
  A save now writes only the pictures that changed since the workspace was opened or last
  saved, and a save with nothing changed finishes at once, with no progress window.
- **The Process dialog took several seconds to open** (8 to 21 seconds on a Surface
  Laptop). Every request to Ollama went to `localhost`, which Windows tries over IPv6 first;
  Ollama listens on IPv4, so each request waited 2 seconds. IDT now uses `127.0.0.1`, and
  an address you've set to `localhost` is changed the same way. The dialog opens in about
  half a second. If you set Ollama up to listen only on IPv6, set the address to
  `http://[::1]:11434`.
- **The Configure dialog now checks every number you type.** Outside the Generation tab,
  a mistyped number was saved as something else without a word: "abc" became 0 seconds
  for the frame interval, or unlimited for Max frames per video, and 150 for image quality
  became 100. Now a number that can't be used gets a message saying the range to enter,
  and nothing is saved until it can be. Each number field's range is also part of its
  name, so a screen reader reads it when you reach the field. The Extract Video Frames and
  Download dialogs work the same way now; their number boxes used to change an
  out-of-range number to the nearest limit without saying so. The frame interval is 0.5
  to 60 seconds and the scene threshold 1 to 100 in both places, and Download's Maximum
  images is left empty for no limit.
- **Help → About said "Version: 1.0.0".** It shows the real version.
- **Check for Updates without an internet connection read out a Python error.** It now
  says it couldn't reach GitHub and to check your connection. When GitHub is limiting
  checks from your network, it says when to try again.
- **The default provider list offered Apple Intelligence on Windows** (and Windows AI on a
  Mac). Each is now listed only where it can run.
- **`idt describe --provider openai` failed on every image with `gpt-5.2`,** the default
  OpenAI model before this release. It
  sent `max_tokens`, which `gpt-5.2` and OpenAI's other reasoning models reject ("Use
  'max_completion_tokens' instead"). It now sends `max_completion_tokens`. Checked live
  with `gpt-4o-mini`, `gpt-5-nano`, `gpt-5-mini` and `gpt-5.2`; with thinking off,
  `gpt-5-nano` dropped from 384 reasoning tokens to none and answered twice as fast.
- **ImageDescriber capped most OpenAI models at 300 tokens and Claude at 1,024,** which
  cut detailed descriptions short. Both caps are now 4,096 unless you set another in
  Generation settings, the same as the command line.
- **Claude Opus 5.5 descriptions failed through the Claude API.** Both the command line
  and ImageDescriber read the first part of Claude's reply as the description. Opus 5.5
  always thinks first, so that part is its (empty) reasoning, with no text. They now use
  the text parts. Checked live with Haiku 5.5, Sonnet 5.5, Opus 5.5 and Haiku 4.5.
- **An empty answer from OpenAI or Claude is now an error,** not a saved blank
  description that counted the picture as described. A refusal or content-filter
  decline marks that one picture and the run carries on.
- **The command line's Claude path now shrinks images over Claude's size limit,** as
  Claude Code already did. A large phone photo no longer gets rejected.
- **ImageDescriber made up to 16 attempts on an image that kept failing.** It is now at
  most 8; dropped connections are still retried.
- **Chat no longer sends a temperature to OpenAI reasoning models,** which only accept
  their default.
- **The old temperature, max tokens, top k, top p and repeat penalty entries are gone
  from the Configure dialog.** They changed settings that nothing has read since the
  command line was rewritten in June, so changing them did nothing. The new Generation
  tab replaces them. Values already in your config file are left alone and ignored.
- ImageDescriber now describes with Ollama through the same code the command line uses,
  so the two no longer behave differently. A request that waits out the full 30-minute
  limit isn't retried.

### Smaller changes

- **The usage line stays in ImageDescriber.** Each description ImageDescriber writes ends
  with a line like `[Token Usage: 4,196 total (3,000 prompt + 1,196 completion) | Time:
  8.12s]`. You still read it with the description in ImageDescriber: the descriptions
  list, the editor and Viewer mode. It's now left out of everything else: copying a
  description, the HTML report and its alt text, the text, CSV and gallery exports,
  `idt show`, `idt combine`, and the description written into a picture's metadata.
  That includes descriptions saved before 4.9.0.
- IDT's links, updater and user guide now point at the TheIdeaPlace organization on
  GitHub. Installed copies keep finding updates.
- **The command line checks numbers when you type them,** with an error that says what
  to enter, before anything runs (exit code 2): `--limit` must be 1 or more (leave it
  out for no limit), a video frame interval 0.5 to 60 seconds, `--scene` 1 to 100,
  `idt watch --interval` and `idt chat --max-tokens` more than 0, and `idt download
  --min-size` in the form `200x200`. Before, `idt watch --interval 0` checked the folder
  without pause, and a malformed `--min-size` was ignored. `idt guideme` asks again when
  the number of pictures to describe is below 1.
- `idt --version` works as well as `idt version`.
- **The Prompt Editor no longer has an API Key field.** What it saved was never used, and
  it sat in the settings file as plain text. Add keys in Configure, on the API Keys tab.
  A key saved there before is left in the file, unused; Configure's API Keys tab is
  where keys are kept.
- **Default prompt style in Configure lists every prompt,** including accessibility,
  aialttext and prompts of your own. It offered a fixed seven.
- The user guide, the configuration guide and the command line's `--help` text were
  checked against what IDT does and corrected in many places: setting up API keys,
  every `idt` command's options and defaults, what `idt export`, `idt combine` and
  `idt embed` write, what the location and date settings send to the AI, and how the
  command line's settings relate to Configure's.

### For screen reader users

- **The HTML report reads each description once.** A picture's alt text was its whole
  description, which was then printed again under it. The alt text is now the picture's
  name and "described below". HEIC pictures in the report now show in a browser.
- **No more "unknown, unknown" on a picture with no descriptions.** The Descriptions list
  reads "No descriptions yet".
- **The description editor no longer starts on a blank line.** Many Ollama descriptions
  began with an empty line, so the first thing heard in the editor was "blank".
  Descriptions are tidied when they're made and when older ones are opened.
- **A folder's context menu opens from the keyboard,** with the Applications key or
  Shift+F10, as well as with a right-click.
- **The batch window's title says how far along the run is:** "45%, 9 of 20 images
  described", followed by the stage.
- **No separator lines are read** in the batch window or Workspace Statistics. Lines of
  "─" characters were list items, read aloud as you arrowed.
- **At the end of a batch the image list item is read once,** not twice.
- **Configure reads settings by name:** "Default provider: Ollama", not
  "default_provider: ollama", including when you change one. Its title is "Configure",
  said once.
- **The Prompt Editor's boxes are named** (Default prompt style, AI provider, Default
  model), its title no longer includes a file name, and the note about a command-line
  flag is gone. For OpenAI or Claude, a read-only box after AI provider says where to add
  the key.
- **The box under the model in Processing Options is named "Model description".**
- **Chat Settings opens on the AI provider,** not the OK button, and the chat window's
  title says "Chat" once.
- **The Save Workspace dialogs say what they want,** "choose the folder to save the
  workspace in" and "Workspace name", rather than reading "less than name greater than".
- **Viewer mode lists descriptions oldest to newest, and opens on the newest.** It used
  to list them by file path, so Home and End stayed on the same two pictures however many
  descriptions came in, even after a refresh. Now End is always the latest description,
  and switching to Viewer mode or refreshing lands on it, so during a run the first thing
  you hear is what just arrived. Chat turns stay together after the picture descriptions.
- **No Tab stop on an empty "panel".** In Viewer mode, Tab stopped on the picture preview,
  an empty panel, between the descriptions list and the description. It now goes
  straight from the list to the description. Editor mode's preview can't take focus
  either.
- **Switching between Editor and Viewer mode is heard straight away.** The switch always
  happened at once, but focus stayed on the view that had just been hidden, so JAWS and
  NVDA said nothing, and it seemed as if the switch hadn't happened. Focus now moves into
  the view you switched to. The Viewer's list says "Viewer, all descriptions". When a
  batch ends, stops or hits an error while you're in the Viewer, focus stays there too.
- **Models are read by name.** ImageDescriber now says "Model: Claude Haiku 5.5" rather
  than the model's ID, `claude-haiku-5-5`, which screen readers read with its dashes. This
  covers:
  - a description's details;
  - the batch progress window;
  - Properties and Workspace Statistics;
  - the chat window;
  - the Viewer.

  An Ollama model keeps its tag, such as `moondream`, since that is its name. Exported
  files keep the ID, which is also what you type with `--model`.
- **Arrowing along the Configure dialog's tabs reaches every tab.** On Windows each
  press of Left or Right moved two tabs, so after the first pass only half the tabs
  could be reached. One press now moves one tab, and Up and Down move between tabs too.
  Enter on a tab goes to that tab's settings list.
- **Each setting's explanation can be reached with Tab.** In the Configure dialog, Tab
  from the settings list goes to a read-only **Explanation** box for the selected
  setting, which you can read line by line, then to **Change Setting**. Before, the
  explanation was only heard after opening Change Setting. The help paragraphs on the
  API Keys and Workspace tabs are read-only text boxes reachable by Tab as well.
- **Generation settings are a list with a single tab stop,** like the rest of the
  Configure dialog. A number you type that can't be used gets a message box saying what
  to enter, not help text, because JAWS doesn't read help text when a control gets
  focus.
- **The Thinking choices are radio items in a submenu,** in IDT Chat's Chat menu and in
  the Session menu of ImageDescriber's chat window, so which one is chosen is read with
  the item.
- **The Ollama pickers say a model is slow in its name** ("(thinks, slower)"), not only
  by a mark you would have to see.
- **Adding an API key goes straight to the key.** On Configure's API Keys tab, the Add
  Key or Replace Key button opens a box titled for the provider selected in the list,
  such as "Add Claude (Anthropic) API Key", with focus already in the key field, which
  is read as "Claude (Anthropic) API key". There's no provider list to get past first.
  A provider in the list is always selected, also after you add, replace or delete a
  key.
- **Test Key's result is read to you.** When you press Test Key, focus moves to the
  read-only **Test result** box, which says "Testing your Claude (Anthropic) key...".
  When the answer comes, if you're still in the box, focus moves to the Test Key button
  and straight back, so JAWS and NVDA read the result.
  The box is after the buttons in the Tab order. A failure puts the short reason on the
  first line, so it is heard first; Down Arrow reads what to do and the provider's own
  message.
- **Delete Description says which description it will delete:** "Delete description 2
  of 3, by Claude Haiku 5.5?" and how it begins. It used to say "the most recent"
  whichever one you were on. After Edit or Delete, the editor stays on that position in
  the list instead of going back to the first description.
- **In Viewer mode, the Descriptions menu works on the description you're reading.**
  Copy Description copies it. The commands that change descriptions say, in a message,
  that this is done in Editor mode, how to switch (View, Application Mode, Editor Mode),
  and which picture to select there. When the Viewer is showing a workflow folder, the
  message says to import it with File, Import Workflow (to Workspace) instead.
- **Messages no longer read "backslash n".** The message after Refresh AI Models and
  the error when Configure couldn't open showed `\n` as text where a line break belonged.

---

## About Image Description Toolkit

**Image Description Toolkit (IDT) writes text descriptions of your images, using AI, in bulk.**

Point it at a folder of photos and it produces a description of each one. Descriptions
can be written for alt text, for cataloging, for making an archive searchable, or for
anyone who needs to know what is in a picture without seeing it.

**Your choice of AI.** Use models that run on your own computer, or paid AI services,
whichever suits the job. With Ollama, Apple Intelligence on a Mac, or Windows AI on a
Copilot+ PC, your photos never leave your machine and there's nothing to pay: no
account, no subscription, no uploading. When you want the most detailed descriptions,
use Claude or OpenAI with your own API key, or Claude or OpenAI's models through the
Claude or ChatGPT subscription you already have; IDT shows what a run is costing as it goes. You can switch between
them at any time, picture by picture or folder by folder.

---

## From 4.8.1: runs that stop when everything is failing

A maintenance release, mostly for the `idt` command-line tool, from runs over an
11,000-picture iPhone library on a network share with Windows AI. How a batch treats a
video whose frames all fail or are declined, and the 25-refusals stop, change in
ImageDescriber too; the rest is the command-line tool.

- **A run stops when every picture is failing the same way.** If 10 different pictures
  or videos in a row fail with exactly the same error, `idt describe`, `idt guideme` and the other
  describing commands now stop, as ImageDescriber already did. Before, they carried on
  through every picture that was left: when Windows AI stopped responding partway
  through a large batch, each picture waited three minutes to time out, with over
  10,000 still to go. A run also stops at once for a problem nothing else will get
  past, such as the Windows AI helper not being installed, and when the provider
  declines 25 different pictures or videos in a row, which usually means it is
  declining the prompt itself. A few declined pictures don't count toward the 10.
- **One video that fails doesn't stop a run.** Windows AI can fail on every frame of a
  video, such as an iPhone screen recording, while describing everything around it.
  Those frames used to stop a batch, at the same place every time it was run. Now,
  in the command-line tool and in ImageDescriber, a video's frames count as one toward
  the 10. Once 3 frames of a video in a row fail the same way, the rest of that video
  is skipped, and the batch carries on with the next picture. The skipped frames stay
  undescribed. The command-line tool counts them at the end of the run and says how to
  try them again. ImageDescriber marks them as failed, and **Process → Process
  Undescribed Images (Entire Workspace)** tries them again. If the batch stopped because the provider stopped working,
  resuming it tries those frames as well.
- **Declined pictures aren't asked about again.** When Windows AI declines a picture
  ("too much text", or its content filter), asking the same way again gets the same
  answer. Before, every run tried them all again, and since they were still
  undescribed they came first: a rerun over an iPhone library opened with a hundred of
  them. Now the command-line tool remembers which pictures a provider, model and
  prompt declined, leaves them out of later runs, and says how many it left out. A
  picture it couldn't read isn't a refusal, so that is tried again. To ask again, use
  another model (with Windows AI, which takes no prompt, another `--model`), another
  prompt style or provider, or `--redescribe`, which describes every picture again. A
  video whose frames are declined is skipped after 3 of them, as for failures, in the
  command-line tool and ImageDescriber, and next time the command-line tool leaves the
  whole video out.
- **Pictures that failed before are tried last, and failing again doesn't stop the
  run.** In the command-line tool, a picture Windows AI couldn't describe is tried
  again, but only after every picture not yet tried. One that fails again exactly as
  it did before doesn't count toward the 10 that stop a run: a rerun of the iPhone
  library stopped at picture 72 when ten such pictures failed again, though Windows AI
  was working. A timeout always counts, and 30 pictures in a row failing again with
  none described still stop the run, so a provider that gets stuck is caught either
  way.
- **It tells you why it stopped, and how to carry on.** The last line says
  **Stopped.** instead of **Done.** and counts the pictures not tried. Next comes the
  reason, then the exact command to carry on from where it stopped. The window title
  says the run stopped early, and the reason is written to the run log. `idt watch`
  stops only the batch that was failing and keeps watching.
- **Describing a folder again doesn't extract its videos' frames again.** `idt
  describe` and `idt video` read every video again on each run, even when its frames
  were already in the workspace. On a large library on a network share, that was up
  to three hours of extraction before a single picture was described. Now a video
  whose frames are all still there, made with the same options, is skipped, and its
  line says **(already extracted)**. A video is extracted again if it was stopped
  partway, if any of its frames were deleted, if reading it ended early (a network
  share dropping out, say), or if you ask for different options, such as `idt video
  --interval 1` after `--interval 5`. Videos in workspaces made before this version,
  or by ImageDescriber, are extracted once more and skipped from then on.

---

## New in 4.8: Windows AI

**On a Copilot+ PC, IDT can now describe your pictures with Windows' own model, on
the PC itself.** The new Windows AI provider runs on the PC's NPU: no API key, no
account, no internet connection and no cost, and your pictures never leave the PC.
It needs a Copilot+ PC with Windows 11 24H2 or later. On a Snapdragon X Elite a
description takes about two to four seconds.

**Setting it up.** The installer does it: leave **Set up Windows AI** ticked. On a
PC with an NPU it adds a small helper that lets IDT reach Windows' model, and the
Windows App Runtime from Microsoft if the PC doesn't already have it (about 100 MB,
downloaded once). Then `idt models --provider Windows-AI` lists its models, or
says what's missing.

**Its models are kinds of description.** Windows' model takes no prompt. It offers
four kinds of description instead, and those are its models: **accessible** (the
default, a long description written for people who are blind or have low vision),
**detailed**, **brief** and **diagram**. Because there's no prompt, the prompt
style isn't used: ImageDescriber's prompt controls say "not used by Windows AI",
and descriptions record the prompt as "none".

```bash
idt describe C:\Photos --provider Windows-AI
idt describe C:\Photos --provider Windows-AI --model brief
```

**Where it works.** `idt describe` and the other describing commands, `idt guideme`
and ImageDescriber. It isn't offered for chat, follow-up questions or auto-rename,
which all need a prompt.

**When it declines a picture.** Windows declines pictures that are mostly text
(OCR suits those better), and some its content filter stops. Each is marked as
failed and the batch carries on. Windows' model also fails on some pictures at
one size and not another, so IDT tries those again at smaller sizes, and most are
then described.

---

## From 4.7: videos and batches

**Videos no longer hold up the rest of a batch.** In ImageDescriber, a batch that
includes videos used to extract every video's frames before describing anything:
more than half an hour with a large phone library on a network share. Now the
photos start being described straight away, and each video's frames join the
batch as soon as that video is extracted.

- The progress window shows both at once: how many images have been described
  (the total grows as videos finish) and an **Extracting Frames** line counting
  the videos. While describing waits for the next video, it says so.
- **Stop** stops describing and extraction together. Videos already extracted
  keep their frames; a video stopped partway is extracted again next time.
- **Pause** pauses describing; extraction carries on in the background.
- While videos are still being extracted, the progress bar shows activity rather
  than a percentage, because the total is still growing. Its label says the total
  isn't known yet, and the time-remaining estimate waits until it can be right.

**Quitting partway through keeps what was done.**

- Quitting while a batch was extracting video frames used to lose every video
  already finished, so the next run extracted them all again. Each video is now
  saved as soon as its frames are extracted.
- A batch that stops because the provider refused it (a sign-out, say), or
  because the app was closed, can be resumed, and resuming picks up where it left
  off: it describes what was left while extracting the videos it hadn't reached.
  A batch you stop yourself isn't offered for resume; **Process → Describe All
  Undescribed** carries on from where it got to.

**Apple Intelligence declining a few photos no longer stops a batch.** Apple's
on-device model declines some ordinary photos. Each one is counted as a failure,
but a run of similar photos no longer looks like the provider has stopped working.
If 25 photos in a row are declined, the batch stops and asks whether to carry on,
because that many usually means the prompt itself is being declined. The declined
photos stay marked as failed; a different prompt style often describes them.

**"Embed description after processing" applies to each batch.** A resumed batch
embeds as the original did. Photos downloaded from a web page and video frames
processed straight after extraction now follow the checkbox; before, they were
never embedded.

**For screen reader users**

- In the progress window, the line you're reading stays selected when lines above
  it appear or disappear, for example when extraction finishes.
- Stopping a batch, or quitting and then cancelling, gives one "Batch processing
  stopped" message. If the batch has to wait for a video to be released first, the
  progress window says "Stopping" in its title, with focus on that line, until it
  has stopped.
- The window title doesn't show a misleading percentage while videos are still
  being extracted.

**Smaller fixes**

- The statistics in the progress window count failures the same way as its
  summary. They could read "Failed: 3" above "4 failed".
- Choosing **Yes** to resume a stopped batch works even while a video is still
  being released; the batch resumes as soon as it can, and the progress window
  says so meanwhile.
- If videos give no frames, ImageDescriber says frames couldn't be extracted
  instead of "All images already have descriptions."
- A new batch no longer inherits queued images from an older stopped batch.

---

## New in 4.6: descriptions that never leave your Mac

macOS 27 includes an AI model that runs on the machine itself, and IDT can now use
it. Pick **Apple Intelligence** as your provider and your photos are described on
your own Mac: no API key, no account, no internet connection, and no cost however
many images you run through it.

It is about four to six seconds an image once it warms up, and what comes back is
real alt text — objects, colours, what is in front of what, laid out left to right —
not a one-line caption.

**What you need**

- A Mac with Apple Silicon running macOS 27 or later.
- Apple Intelligence switched on in **System Settings → Apple Intelligence & Siri**,
  with its model downloaded.
- One command, once per machine, typed by an administrator:

```
sudo fm license
```

That last step is Apple's licence agreement for the on-device model. It applies to
everyone who uses the Mac, so it needs an administrator and IDT cannot do it for you.
Run `idt models --provider apple` afterwards and IDT will tell you whether this Mac is
ready — and if not, which of the three things above is missing. On a Mac that cannot
run it at all, the option is hidden rather than offered and then failing.

**What to expect from it.** It is a small model compared with Claude or GPT. Expect
shorter, plainer descriptions, less interpretation, and less certainty about small
text inside a picture. If you want the most detailed result, use a cloud provider.
If you want something free, fast and completely private, this is the one to reach
for. Every prompt style works with it — `detailed`, `accessibility`, `artistic` and
the rest each change the output the way they do everywhere else.

**It refuses some pictures.** The on-device model declines certain images outright —
IDT says so plainly, and the run carries on to the next one. Retrying the same request
will not help, but a different prompt style often will, and which one is not
predictable: on one photo of a museum taxidermy display, `narrative` and `detailed`
worked on one machine while `accessibility` and `artistic` worked on another. The
shorter styles are refused most often, `aialttext` and `simple` among them, which is
worth knowing if you are generating alt text. `docs/apple-intelligence-safety-refusals.md`
records everything that was measured, and ships a script that reproduces it.

One limit worth knowing: the on-device model holds about 4,096 tokens in total, an
order of magnitude less than the cloud models. That is ample for describing images,
but **chats** reach the limit quickly. When one does, IDT says so and asks you to
start a new conversation rather than silently retrying something that cannot work.

---

## New in 4.6: Claude on the subscription you already pay for

If you have Claude Pro or Max, IDT can now use that subscription instead of an API
key. Choose **Claude Code** as your provider, sign in once, and requests count
against your plan rather than charging an API account.

```
claude auth login
```

Pick `haiku`, `sonnet` or `opus`. Each is an alias the Claude Code app resolves to
the current model of that tier, so the list cannot go stale the way a hardcoded one
does.

**What it costs you.** Not money, but some of your plan's allowance. A measured run
of 103 images used at most about 4% of a five-hour window on a Pro plan. Each image
goes on its own with a short instruction and none of Claude Code's usual extras, so
it costs roughly what the same request would through the API. Describing images
draws on the same allowance as your ordinary Claude conversations, so a long coding
session can use more of it than a folder of photos will.

IDT refuses to use Claude Code if it is signed in any other way — with an API key,
say — because that would bill an API account, which is the opposite of the point.
The provider only appears once Claude Code is installed.

---

## The three applications

IDT is three programs that share everything — the same AI providers, the same
settings, the same files on disk. Use whichever suits the moment; you can start work
in one and finish in another.

**ImageDescriber** — a desktop app. Load a folder, pick a model and a description
style, and watch descriptions appear. Review and edit them, browse your images, ask
follow-up questions about a picture in a chat window, and export when you're done.

**IDT Chat** — a standalone chat client for Ollama, Claude, OpenAI, Claude Code and
Apple Intelligence, built for keyboard and screen reader use. Introduced in 4.5; the
two new providers reach it in this release.

**idt** — a command-line tool for doing the same thing to thousands of files without
supervision, or wiring IDT into a script.

---

## Getting started

### The desktop app

1. Install and launch **ImageDescriber**.
2. **File → Load Directory** (Ctrl+L) and choose a folder of images.
3. Pick a provider and a description style.
4. **Process → Process Undescribed Images (Entire Workspace)**. To do one folder
   at a time instead, use **Process → Process Undescribed in Selected Folder**.

That's the whole loop. If you have no AI provider set up yet, see below — start with
Ollama.

### The chat client

Launch **IDT Chat**, type a message, and press `Enter`. The first message asks which
provider and model you want. With Ollama running it needs no key and no setup.

### The command line

```
idt guideme
```

An interactive wizard that asks what you want, shows you the exact command it would
run, and offers to run it. Made to be read aloud — numbered choices, no spinners, no
ANSI escapes.

Once you know what you want:

```
idt describe ~/Pictures/Vacation/
```

---

## You need an AI provider

IDT does not include an AI model. Choose one:

| Provider | Cost | Runs where | Notes |
|---|---|---|---|
| **[Ollama](https://ollama.com)** | Free | Your machine | **Recommended to start.** Nothing leaves your computer. The Windows installer can set it up for you. |
| **Claude** (Anthropic) | Paid API | Cloud | Highest quality. Needs an API key: add it in ImageDescriber's Configure → API Keys, or set `ANTHROPIC_API_KEY`. |
| **OpenAI GPT** | Paid API | Cloud | Needs an API key: add it in Configure → API Keys, or set `OPENAI_API_KEY`. |
| **Apple Intelligence** | Free | Your Mac | **New in 4.6.** macOS 27 on Apple Silicon. Nothing leaves the machine. |
| **Claude Code** | Your Claude plan | Cloud | **New in 4.6.** Uses a Pro/Max subscription instead of an API key. |
| **Codex** | Your ChatGPT plan | Cloud | Added in 4.9.3. Uses a ChatGPT subscription instead of an API key. Describes; can't chat. |
| **Windows AI** | Free | Your PC | **New in 4.8.** A Copilot+ PC with Windows 11 24H2 or later. Nothing leaves the machine. Describes; can't chat. |
| **MLX** | Free | Your Mac | Apple Silicon only, and **ImageDescriber only** — see below. |

**Why MLX is in ImageDescriber but not IDT Chat.** MLX needs Apple's `mlx` and
`mlx-vlm` libraries, which are large: bundling them into IDT Chat would take it
from about 40 MB to around 350 MB. That is worth paying in ImageDescriber,
where describing a folder of photos locally is the whole point. It is worth
much less in a chat client, because Ollama now runs several models through MLX
on Apple Silicon itself — chatting with Ollama on a Mac already gets you the
Metal acceleration, without a second copy of the libraries. If you specifically
want to chat with an MLX model, ImageDescriber's own chat window offers it. IDT
Chat hides the option rather than listing one that would fail the moment you
picked it.

With Ollama you also need a vision model — `ollama pull minicpm-v4.6` gets you one.
8 GB of RAM is a realistic minimum for local models; cloud providers have no such
requirement.

---

## What it does

**Describes images in bulk.** JPEG, PNG, WebP, TIFF, HEIC/HEIF (iPhone photos), and
more. Point it at a folder and walk away.

**Describes video.** Extracts frames — at a fixed interval, or only where the scene
changes — and describes those.

**Description styles.** Several built in, from one-line alt text to detailed prose,
and you can write your own. The style is the prompt sent to the AI, and editing it is
a first-class feature rather than something buried in a config file.

**Tells the AI where and when the photo was taken.** If an image carries GPS
coordinates and a date, IDT can include them in the prompt, which measurably improves
descriptions. Optionally it will look up the city and state. Off by default; nothing
is sent anywhere unless you turn geocoding on.

**Writes descriptions into the image files.** `idt embed` copies your images and
writes the description into EXIF and XMP metadata, so it travels with the file and
shows up in Windows Explorer, Lightroom, Bridge, and Apple Photos. Your originals are
never modified.

**Downloads images from a web page** and describes them in one pass — useful for
generating alt text for a site.

**Exports** to HTML, CSV, or plain text.

**Chat about an image.** Ask follow-up questions about a specific picture in the
desktop app.

**Watches a folder** and describes new images as they land in it.

---

## Where your work is kept

Everything for a job lives in one folder you name, ending in `.idtw` — for example
`MyTrip.idtw`. It holds copies of your images, their descriptions, any chat sessions,
and anything generated along the way. Move it, back it up, or send it to someone else
and it all comes with you. Both applications read and write the same bundle.

**Your original photos are never moved or modified.**

---

## From 4.5: screen reader and keyboard fixes

Three classes of bug that a sighted spot-check would never surface.

**VoiceOver now reads the name of every field on macOS.** Tabbing to a text box, list
or picker announced its contents but never its label. The labels were there — VoiceOver
could find them by exploring — but nothing connected them to the control. The cause was
that wx has no working way to name a control for VoiceOver: `SetAccessible()` raises
`NotImplementedError` there, and `SetName()` reaches no NSAccessibility attribute. Names
are now set on the native view directly.

Worse, ImageDescriber's own `set_accessible_name()` helper called a wxPython method that
**does not exist**, behind a `hasattr` guard that was therefore always false. All 31 of
its call sites did nothing, on Windows as much as on macOS. The dialogs looked carefully
labelled and were not.

**Keyboard shortcuts no longer take over platform standards.** wx maps every `Ctrl`
accelerator to `Cmd` on macOS, so one shortcut has to clear two sets of conventions.
`Ctrl+M` for Change Model shadowed Minimise; `Ctrl+P` for Edit Prompts sat on Print;
`Ctrl+C` meant "copy the selected message" application-wide, which made `Cmd+C` useless
in every text box. IDT Chat also had no Edit menu at all — and on macOS that menu is
what makes `Cmd+A`, `Cmd+V` and `Cmd+Z` work in *any* text field, so pasting an API key
was impossible.

**A control could outrank the menu bar, on both platforms.** On macOS an `&` in a button
label becomes a Command key equivalent on the native button, and AppKit offers those
before the menu bar: `&Attach Files...` owned `Cmd+A` and opened a file picker instead of
selecting text. On Windows the same ampersands are the `Alt` keys, and a control answers
before the menu — so the attachments list had taken `Alt+C` away from the Chat menu, and
nine letters in ImageDescriber's menus were claimed twice and did nothing on the first
press.

Every accelerator and every `Alt` key in both applications is now written down, per
platform, and checked against the source by the test suite.

---

## From 4.5: embedded descriptions you can actually find, and a TIFF fix

Descriptions can be written into the image files themselves, so they travel with the
photo. The guide explained how to put them in and never said how to get them back out,
which made the whole feature hard to trust: you get a folder of copies and no way to
confirm anything happened.

**The user guide now says where to look**, on both platforms. On Windows: switch File
Explorer to Details view, tab to the column headers, press `Shift+F10`, and turn on
**Comments** or **Title** — then arrowing down the list reads each description along with
its file name. Which column works depends on the format, so the guide spells that out;
PNG has no EXIF at all and only appears under Title. On macOS: `Cmd+I` for Get Info,
Preview's Inspector, Spotlight, `mdls`, or Photos captions. It also warns that Finder's
**Comments** column is a note Finder keeps on the side and *not* the embedded
description — switching it on shows nothing, which looks exactly like a failed embed.

**Embedding into a TIFF used to destroy the file.** `.tif` and `.tiff` were handed to the
JPEG writer, which injected a JPEG segment over the TIFF byte-order magic. The result was
not a TIFF missing its description; it was a file Pillow, Explorer and Preview all refused
to open. Nothing raised an error — the embed reported success and handed back dead files.
TIFF now has its own writer, and multi-page TIFFs keep every page.

Every claim in the new instructions is checked by the test suite against the real thing:
the actual Explorer column values on Windows, and on macOS the ImageIO framework that Get
Info and Preview read through.

---

## Built to be usable without sight

The desktop app is built for screen reader users, not merely checked afterwards.
Controls are labelled, the window title reports progress (`72%, 36 of 50 images
described`) so you can check status without hunting, lists are single tab stops that
read as one coherent line instead of scattered columns, and the CLI wizard is written
to be listened to.

This is the point of the tool, not a feature of it.

The model pickers follow the same rule. When a refreshed list arrives while you are
choosing, IDT does not rebuild the control underneath you — it says so on the status
line and leaves your selection alone.

---

## It tells you when there's an update

IDT notices when a newer version is out.

**ImageDescriber** checks quietly at most once a day and says nothing unless there is
something to report. **Help → Check for Updates...** asks on demand, and **Help →
Automatically Check for Updates** turns the automatic check off. From a terminal,
`idt update` reports the same thing.

When an update exists you get **Download**, **Skip This Version**, or **Later**. On
Windows, Download closes the app and runs the installer, having first verified the
download against the release's published SHA-256. On macOS the disk image is saved to
your Downloads folder and shown in Finder; a disk image can't replace a running app,
so the final drag is yours.

`idt update` reports only — installing is the installer's job, and one installer
updates both applications. The check reads GitHub's public releases list and nothing
else — no account, no telemetry, nothing sent.

---

## Command reference

```
idt guideme     Interactive wizard — start here
idt describe    Describe a folder, a bundle, or paths piped from stdin
idt download    Fetch images from a web page (--describe to describe them)
idt video       Extract video frames and optionally describe them
idt embed       Write descriptions into image metadata (EXIF + XMP)
idt export      HTML, CSV, or text output
idt show        Print descriptions (--json to pipe elsewhere)
idt status      How far along a job is
idt stats       Token usage and cost estimates
idt combine     Merge descriptions across several jobs
idt watch       Monitor a folder and describe new arrivals
idt chat        Chat with a model from the terminal
idt models      What models are available (--refresh, --all)
idt prompts     What description styles exist
idt config      Set your defaults
idt update      Check for a newer release
idt version     Version information
```

`idt <command> --help` for options.

---

## Help

- **[User Guide](https://theideaplace.github.io/Image-Description-Toolkit/user-guide.html)** — the full manual
- **[Report an issue](https://github.com/TheIdeaPlace/Image-Description-Toolkit/issues)**
- In the desktop app: **Help → User Guide**

---

## Providers as of this release

Run `idt models` to see exactly what your own API keys give you. As of this release the
models each provider recommends for describing images:

| Provider | Recommended models |
|---|---|
| Claude | `claude-haiku-5-5` (the default), `claude-sonnet-5-6`, `claude-opus-5-6` |
| OpenAI | `gpt-6-luna` (the default), `gpt-6.1-terra`, `gpt-6.2-sol`, `gpt-6.2-astra` |
| Ollama | whatever you've pulled — `idt models --provider ollama` |
| Claude Code | `haiku`, `sonnet`, `opus` — aliases that always point at the current model of each tier |
| Codex | whatever `idt models --provider codex` lists; Codex supplies the list |
| Apple Intelligence | `system` — the one on-device model; run `idt models --provider apple` to check this Mac is ready |
| Windows AI | `accessible`, `detailed`, `brief`, `diagram` — the kinds of description; run `idt models --provider Windows-AI` to check this PC is ready |

---

## Download

| File | Platform | What it is |
|---|---|---|
| **`ImageDescriptionToolkitSetup-4.9.5-windows.exe`** | Windows 10/11, 64-bit | **Start here.** Installs all three applications. |
| **`IDT-4.9.5-macos-arm64.dmg`** | macOS, Apple Silicon | **Start here.** Contains all three. |
| `idt-4.9.5-windows-x64.zip` | Windows | Just the command-line tool, no installer |
| `ImageDescriber-4.9.5-windows-x64.zip` | Windows | Just the image GUI, no installer |
| `IDTChat-4.9.5-windows-x64.zip` | Windows | Just the chat client, no installer |
| `idt-4.9.5-macos-arm64.tar.gz` | macOS | Just the command-line tool |
| `SHA256SUMS.txt` | — | Checksums, if you want to verify your download |

No Python, no dependencies. The Windows installer is signed; the macOS build is signed
and notarized by Apple.

**Updating on a Mac:** quit ImageDescriber and IDT Chat first, then drag the `IDT` folder
from the disk image to Applications, replacing the old one.

The standalone zips are for people who want one tool and no installer. Each holds a
folder: unzip it and run the `.exe` inside, keeping the `-lib` folder next to it. Most
people want the installer, which puts all three on the Start menu.
