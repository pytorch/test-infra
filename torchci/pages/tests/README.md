# Tests page

`/tests/[organization]/[repo]` lists a repository's tests: the test hub's main
page, built on the [HUD API](../../app/api/README.md)'s `GET /api/tests`, with
the figures of the band above its table from `GET /api/tests/summary`.
`/tests/[organization]/[repo]/test/[test_id]` is one test's own page, built on
`GET /api/tests/test/{test_id}`; its section is [below](#test-page).
`/tests/[organization]/[repo]/commit/[sha]` is one commit's page, built on
`GET /api/tests/commit/{sha}/summary` and `GET /api/tests/commit/{sha}`, with
GreenLight's verdict from `GET /api/tests/commit/{sha}/greenlight`; its
section is [below](#commit-page).
`/tests/[organization]/[repo]/pull/[number]` opens the commit page of a pull
request's newest head, found by `GET /api/tests/pull/{number}`; its section
is [below](#pull-request-page).
`/tests/[organization]/[repo]/cost` says where a repository's runner-hours
went, from `GET /api/tests/cost`; its section is [below](#cost-page). The
tests page and the cost page link each other with the tabs at their top
(`HubTabs`).
`/tests` redirects to `/tests/pytorch/pytorch` (a `redirects()` entry in
`next.config.js`). The HUD navigation bar's Tests entry, the first on its
right side, is a dropdown of the tests pages of `pytorch/pytorch` and
`pytorch/executorch` (`testsDropdown` in `components/layout/NavBar.tsx`,
where another repository is one more name in the list). Its title is still a
link straight to `/tests/pytorch/pytorch`, the first of them, except on a
touch device, where a tap on it opens the dropdown. The other files in
`pages/tests/` (`search.tsx`, `fileReport.tsx`, `testInfo.tsx`) predate the
hub, read `pages/api/flaky-tests/`, and follow none of the conventions below.

This file is for the people who work on the page: the rules it keeps, where
its pieces live, and the decisions that are not obvious from the code. The
[OpenAPI document](https://hud.pytorch.org/api/openapi.json) is the reference
for the data it shows, and lists the pages under its `pages` tag with the
parameters they read from their URLs (the API README's
[HUD pages](../../app/api/README.md#hud-pages)); every API response carries
the page that shows it as `hud_url`.

## Best Practice

- The page never queries the database. Every byte it shows comes from an
  endpoint under `/api/tests`: no ClickHouse client, no SQL, no
  `queryClickhouse`, no `/api/clickhouse` named queries, no `pages/api/`
  endpoints. The API is the one contract: it validates parameters, documents
  its response, hands out cursors, and is where queries are measured and
  optimized. When the page needs data the API does not have, extend the API
  first, following its README, then the page.
- The pages are public, though the API is behind its GitHub gate: the routes
  the pages read let a page's own requests through without a credential
  (`admitHudPages` in `lib/api/auth.ts`, the API README's
  [Authentication](../../app/api/README.md#authentication)), so no page asks
  its reader to sign in. A page that starts reading another route opens that
  route to the pages in the same change.
- From `lib/api/` import types (`import type { ... }`) and, at run time, only
  the parameter definitions in `lib/api/tests/pages/parameters.ts`: the
  page's URL query defined as the API's own zod definitions, picked by name
  for the table page and added to for the test page, so the page reads its
  URL (`decodePageQuery`) and writes it (`pageUrlParams`) with exactly what
  the API validates with, and the OpenAPI document lists the page from the
  same objects. That module is zod and the registry alone; no handler, query
  or database client reaches the client bundle. The page depends on the API's
  response shape and parameter definitions, nothing deeper.
- Spell out no catalog value. The row's choices, their labels and their
  defaults come from `GET /api/tests/options` at run time
  (`useTestsOptions`), so a window, code source or language added to or
  removed from the API, a device, Python version or workflow newly recorded,
  or a default changed there, reaches the page with no page change.
  The page reads the options first, resolves the URL against them
  (`resolveTestsQuery`), and only then asks for the list, naming its
  `window`, `ran_on`, any `language`, any facet value and any name filter
  explicitly: the request says exactly what the row shows, even if a
  deploy lands between the two requests. The page knows the API's parameter
  _names_, the fifteen facets and the four name filters in
  `lib/tests/facets.ts`, each checked by the compiler against the page's
  parameter definitions, and never their catalog values; the labels of the
  environment cells come from the options too. The sort's default,
  `DEFAULT_TESTS_SORT`, is the API's own `DEFAULT_SORT`. The band's views are
  the options' as well: a view's name, its caption, what its figure is
  (`figure.kind`) and what choosing it asks for, and the dots of its cell
  are read off the statuses its figure counts or its own parameters narrow
  to (`viewStatuses`), so a view added to the API, renamed or redefined there is
  a cell with no page change. Only a new
  kind of figure needs one (`figureText` sets a dash for a kind it does not
  know).
- A repository's pages open with the hub's row, and the row is their title.
  The pages a repository has in the hub, the ones in the tabs, each begin
  with `HubTabs`: the repository, a tab per page and, at the row's right
  end, the page's own choices, the ones that apply to everything the page
  shows, passed as the row's children, each a `HubSelect`: a control that
  names what it chooses and says the choice, "Window 3 hours". No title
  sentence follows the row, and no choice is a pill inside running text:
  the tests page had both until 2026-11-24, and its choices were easy to
  miss. The row gives the page its `h1`, out of sight, and the page's
  content starts under it. A choice that narrows one part of a page stays
  with that part, as a column's filter stays in its header. A page added
  to the hub is one more entry in `PAGES` and starts this way. The cost
  page's choices are the row's too: the attribution and the workflow scope
  each a `HubSelect`, "Split by Occupancy" and "Workflows All", and the
  rates file a split button in a key's frame
  (`hubKeyFrameSx`), "Download rates | Add rates…", since a file is fetched
  and added rather than chosen. Under the row, a page's
  headline figures are a band of cells (`FigureBand`), a name over a figure
  and its caption: the tests page's starter queries and the cost page's
  facts are one look, and neither is a row of pills. The row's details are
  under [Rendering decisions](#rendering-decisions). The rule is for the
  pages in the tabs: a test's page and a commit's are each about one thing
  and open with a breadcrumb back to these (`PageHeader`).
- Both themes, always. Colors come from the theme palette through
  `useTheme()`: text colors, the divider for hairlines, the greys of the
  pills. Nothing is painted a fixed color.
- Times are filled in on the client only, inside an effect. The server does
  not know the viewer's time zone and would print the wrong wall-clock time.
- Keep logic that needs no React in `lib/tests/` and unit test it in
  `test/tests/`; keep components thin.

## URL and state

- `sort` carries the API's own sort parameter, for example
  `?sort=-file,-suite,-case_name`, and is left off at the API's default, the
  Health header's chain worst first,
  `-status,-failure_rate,-failed_runs,-last_failed_at,-skip_rate,-mean_passed_duration_milliseconds`.
  Next.js encodes the commas as `%2C`; that is fine. A sort the
  API accepts but no header stands for, such as `-runs`, still works and shows
  no arrow; an invalid one shows the API's error text above an empty table.
- `window`, `ran_on` and `language` carry the row's choices in the API's
  spelling, left off at the defaults:
  `?window=1d&ran_on=main,pull_request&language=python&language=cpp`.
  `language` repeats once per checked language because the API reads a comma
  in it literally; nothing checked means all languages. A value the options
  do not offer is dropped, and a choice left empty by that falls back to the
  API's default, so a stale deep link still shows a page. `ran_on` never
  empties: the menu disables its last checked source. Any change of the
  query restarts paging. The sort is read and written on its own, so a
  header works before the options have arrived.
- The facet filters travel the same way, each under the API's own parameter
  name, repeated once per checked value and left off when nothing is
  checked: `?accelerator=cuda&accelerator_version=13.2&device_name=NVIDIA%20L4&python_version=3.11&test_config=default`.
  They are exact filters ANDed across facets and ORed within one, as the API
  defines them, so a pair chosen from a cell, CUDA with 13.2, is two
  parameters. A value the options do not offer is dropped like any other.
  The row never shows them: they belong to their columns, and their
  headers show them.
- `file`, `suite`, `case_name` and `declared_case_name` carry the API's exact
  filters on the test's name, repeated once per value and left off when none
  (`NAME_FILTERS` in `lib/tests/facets.ts`, `nameFilters` in the query):
  `?file=test%2Ftest_torch.py&case_name=test_add`. No menu sets them: a link
  does, the API's `hud_url` for a request that used them, say. The Name
  header shows each as a chip on the search field's rows beneath the text
  (`NameSearch`), the filter's name muted, then the value, then a button that
  takes that value out of the URL. A chip is as wide as its text, and the
  chips wrap onto as many rows as they need (`NAME_FILTER_ROW_HEIGHT` each),
  so nothing is cut off; only a value wider than the whole field ends in an
  ellipsis, whole in the chip's title. The field measures its own height with
  a `ResizeObserver` and reports how much taller than a key it is, and the
  header band grows by that (`columnHeaderHeightFor`), so the other headers'
  labels and keys stay centered. They go to the API as written, once each, and
  a view chosen in the band clears them as it clears the search. Without them a link for a
  request filtered by file would have shown the whole table; the API's
  `hud_url` is null rather than that for the list filters the page still
  lacks, the catalog ids and `env_vars`.
- `search` carries the Name header's search text as typed, under the API's
  own parameter, and is left off when empty. Typing does not write the URL at
  once: the text is held on the page (`typedSearch`) and the URL follows
  after a 750 ms pause in typing (`SEARCH_PAUSE_MS`), by `router.replace`,
  so a keystroke neither fetches a page nor adds a history entry. The pause
  is long because each search the URL takes is a full query that the
  database runs to the end whether or not the browser still wants it, and
  the half-second hesitations of a name typed from memory fired four queries
  per search at 250 ms. A file or suite clicked in a cell, or Enter in the
  field, writes the URL at once with `router.push`. Until the URL has caught
  up the listing is told the query is pending.
- Headers toggle between ascending and descending with no unsorted state. An
  unsorted state would fall back to the default and make ascending Health
  unreachable from the default. Name sorts by `file`, `suite`, `case_name`
  together; Mean Passed Duration sorts by
  `mean_passed_duration_milliseconds`, descending first, since a reader
  looking at durations wants the slowest first, and the API puts the tests
  without a pass, which have no mean, last in either direction. The mapping
  is `TESTS_TABLE_SORT_FIELDS`, and a new sortable column is one more entry
  there. Environment sorts by its eleven fields in one chain, accelerator and
  its version, device and its count, Python, OS and its version, architecture
  and capability, compiler and its version, so like sorts with like in the
  order the cell sets them; Test Config sorts by `test_config`; Owners by `owner`. A header click
  sorts the whole chain in one direction, so the URL carries all eleven
  fields; a URL ordering by some of them is a sort no header stands for.
- A cell of the band above the table (`ViewBand`, with `lib/tests/views.ts`)
  writes its view's query: the view's `params`, served by
  `GET /api/tests/options`, are read exactly as a page URL is
  (`testsQueryFromUrl`, then `resolveTestsQuery`) and written back with
  `testsUrlParams`, so the URL carries ordinary parameters, never a view id,
  and a shared link means the same thing after a view's definition changes.
  Choosing a view starts from a clean query (`chooseView`): every parameter
  the view leaves out returns to its default, the search and the name filters
  included, and text still being typed is dropped. The window and the
  languages are the exception. They are the reader's, the two of the row's
  choices that a view can leave alone, so they stay unless the view sets its
  own. Two views set a window: the first, the default table, the default
  window of 3 hours, and Blocking viable/strict its 12 hours. Choosing
  either moves the row's window to its own, and the figures of the cells
  that follow the row's window with it; clearing Blocking viable/strict
  returns the window to its default. The band's
  figures are read over the same two choices, a view's own window standing,
  so a cell's figure is the figure of what choosing it shows: `test/tests/views.test.ts` holds the page
  and the API to that, for every view, window and choice of languages.
- A cell is marked only while the table shows exactly its view
  (`activeViewIds`): the view, chosen now, would change nothing. A filter, a
  search, a sort or a code source the view does not ask for unmarks it, so no
  cell stays marked over a table that shows something else. The chips this
  band replaced did: a chip stayed chosen while its own parameters held,
  whatever else narrowed the table. Changing the window or the languages
  keeps the mark, since they are the reader's, except on a view that sets its
  own: Blocking viable/strict is unmarked outside its 12 hours, and the
  first view, Unhealthy, outside the default 3. While the
  search is being typed no cell is marked, since the table has already left
  the view the URL still names. A click on the marked cell returns its view's
  parameters to their defaults (`withoutView`), which leaves the list's
  defaults in the reader's window and languages. In the default window those
  defaults are a view too, the first: the page opens with its cell marked,
  clearing another view there leads to it, and its own cell has nothing to
  clear, so a click on it while it is marked does nothing
  (`clearableViewIds`: the marked views whose clearing would change the
  page). In another window the defaults are no view, and no cell is marked
  over them. There is no Reset control:
  the page's own tab leads to the page without parameters. Options cached
  from before views existed offer none, and the band is not shown.
- Why the first view is the defaults and not a filter. The defaults list
  every row, the unhealthy ones first, failing and then flaky (`-status`
  leads the default sort). For some hours on 2026-11-24 the first cell, then
  named Failing, was a view of the failing rows alone, `status=failing`:
  exactly the rows the default table begins with, in the same order. With a
  page or more of failing rows, choosing it changed nothing a reader could
  see, and the page opened with no cell marked over a table that showed what
  the Failing cell promised. So the view is the defaults, marked on arrival,
  and only its figure is of some of its rows (the view's `figure.params`,
  which `GET /api/tests/summary` adds to the view's own when it counts). The
  URL `?status=failing` is the defaults with a filter: it marks no cell.
- Why the first view names the default window. Until 2026-11-24 it named
  none: it was the list's defaults in whatever window the page was in, like
  the views after Blocking viable/strict, so its cell was marked at 12 hours
  or 7 days, and choosing it kept the page's window. Once the default window
  was 3 hours and no longer Blocking viable/strict's own, that showed:
  choosing Blocking viable/strict moved the page to 12 hours, and choosing
  the first cell after it left the page at 12 hours with the first cell
  marked. The user, the same day: "the first pill should also be 3 hours
  instead of 12 hours to match the default table... this doesn't make sense
  why the default table is highlighting the cell when they differ on the
  window." The first cell stands for the default table, and that table is
  of the default window, so the view now says so
  (`window` in its `params`, `DEFAULT_WINDOW`): choosing it returns the
  page to 3 hours from any window, no other window marks it, and its figure
  is of 3 hours whatever the row's window, which is why its caption ends
  ", 3 hours" as Blocking viable/strict's ends ", 12 hours". The matching
  code did not change (`chooseView`, `activeViewIds`); the view it was given
  did. The languages are still the reader's for every view, the first
  included: with a language chosen the first cell stays marked and counts
  that language's rows. The four views that name no window still follow the
  row's.
- Why the first cell says Unhealthy and counts the flaky rows too. It said
  Failing, over a count of the failing rows, until later on 2026-11-24: the
  user found Failing the wrong term for the cell and Unhealthy the better
  one. The figure was made to count what the new name says, which the user
  did not ask for in so many words: the failing and the flaky rows
  (`status=failing&status=flaky`, captioned "failing or flaky" and then
  the view's window), each with a
  run that had a failed attempt, which are the rows the default table shows
  ahead of its healthy ones. Under "Unhealthy", a count of the failing rows
  alone would say that a flaky row is healthy. The cell has a dot for each
  of the two statuses. Live at 01:00 UTC on 2026-11-25 (main, 3 hours) the
  count was 73, 18 failing and 55 flaky. To count the failing rows alone
  again, change the figure's `status` and caption in
  `lib/api/tests/options/views.ts` and record the summary's bundle again,
  since a binding changes.
- Paging follows the API's cursors one page at a time. The table keeps the
  cursor that fetched each visited page, so previous works; any change of the
  query restarts the walk. That state is derived during render, never synced by an
  effect, so a new query is never fetched with an old cursor. The page and
  cursor are not in the URL.
- The footer shows only the range on screen, "26–50", never a total. The API
  has no total, and an exact count exists only once the last page has been
  reached, so "of N" would appear on one page and not the others.

## Rendering decisions

- A row is one API entry: one test in one environment with one env var set.
  The same test appears once per configuration, thirteen times on average on
  2026-10-25, so the Environment and Config cells are what tell a test's rows
  apart; they are set to be scanned, not read in full.
- Environment (`Environment`, tokens from `lib/tests/environment.ts`) is two
  lines in the table's two voices: full strength, what torch was built for
  and the device it ran on, "CUDA 13.2 · NVIDIA H100 80GB HBM3 ×4"; muted and
  at caption size beneath, the Python and the platform, "Python 3.11 · Linux
  22.04 · x86_64 avx2 · GCC 11.4". The eleven catalog fields pair into these
  six tokens, a thing with its version or count (`TOKEN_PAIRS`, `pairText`):
  an empty half is left out, so a CPU build reads "CPU" and has no device
  token, and a device is counted only when there are several. Proper names
  take the options' labels (CUDA, Linux, GCC); versions, architectures,
  capabilities and device names are the catalog's own. The column is wide
  enough for the longest second line the catalog produces, the Windows
  build's "Python 3.10 · Windows 10.0.17763 · x86_64 avx512 · MSVC
  194234444", so no line is cut off; a longer one would end in an ellipsis.
  The tooltip lists all eleven fields as the catalog records them. A null
  environment reads "unknown environment".
- Test Config (`Config`) is the env var set's `TEST_CONFIG`, "default",
  "slow", "inductor", with a badge in the band's grey counting the set's
  other variables, "+2"; hovering the name or the badge lists every variable
  of the set as `NAME=value` in one tooltip, the config first and the rest
  by name; beneath, muted
  and at caption size, the workflows that called the configuration in the
  window, each by its file, "pull.yml · trunk.yml" (`workflowName` in
  `lib/workflowName.ts` strips the `.github/workflows/` every workflow
  shares; the options endpoint labels its values with the same function, and
  the cell never depends on the options for it), with the full path as the
  name's tooltip (`Token.tooltip`, which `FilterToken` shows and adds to its
  label). The line shows
  the names that fit a character budget (`fitTokens` with
  `WORKFLOW_LINE_BUDGET`, always at least one) and counts the rest, "+1",
  which hovering lists by path, so nothing is cut off (`CountedTokenLine`,
  which the Owners cell shares); on main a configuration has one workflow in
  93% of rows and two in the rest. The cell itself has no tooltip: what the
  column means is said once, in its header. The variable name is the one API
  value the page spells, because it is what the API's `test_config` parameter
  reads (`CONFIG_VARIABLE`). Its header's filter covers both the test config
  and the workflow (`workflow_path`, which the API filters but does not sort
  on; the header sorts by `test_config` alone).
- Owners (`Owners`) is the owner labels of the test's file as the API gives
  them, without the `module: ` prefix, "nn", each a filtering token on one
  line; a muted dash for a file without owners. More labels than the line
  holds are counted, "+1", and listed on hover (`CountedTokenLine` with
  `OWNER_LINE_BUDGET`; on 2026-10-25, 2,011 of 2,014 owned files had one
  label). Its header filters by `owner` and sorts by it: the API orders by
  the alphabetically first label and puts unowned tests last in either
  direction.
- Every header's label carries the column's description as a tooltip
  (`ColumnTitle`, `descriptionsFor` in `TestsTable`): the one place that explains a column, so no cell repeats it. A description is a plain sentence or two in the page owner's words (`descriptionsFor`), nothing more: Health's lists what each status means, one per line, and the two that depend on the window name the one in force, "within the last 12 hours", which the page passes as `windowLabel`. The label keeps the grid's own
  class, so it shares the header style and still sorts on click. The sorted
  column's header is marked as the active control it is, like a filled filter
  key: its label and its arrow take the accent color (as text on the band, a
  step darker in light mode and a step lighter in dark mode, `sortedHeaderText`,
  so it reads at 5.0:1 and 4.0:1 where the accent itself would be 4.0:1 and
  3.1:1) and an accent rule, 2px, runs along its bottom edge for the width of
  the column (an inset shadow, so the header keeps its height). The arrow
  alone was easy to miss.
- The Health, Environment, Test Config and Owners headers each hold their
  column's filter (`HeaderFilter`): a small key at the header's right edge, a rounded
  square on the page's background with an edge in the band's rule grey
  (`headerColors`, which the grid's styles share), so it stands off the band
  as a control in either theme. It holds an outlined funnel in the text
  color while nothing is chosen and is filled in the accent color, with a
  solid funnel, while something is, with what is chosen as its tooltip,
  "Filtering environment by CUDA
  13.2 · Python 3.11" (`facetsPhrase`: a pair chosen one value each as its
  token, any other facet as alternatives, a bare version with its title). It
  opens the column's facet menu (`FacetMenu`), under a first item, "Any
  environment", that stands for no choice and clears the column's facets.
  The Health and Owners menus list their one facet's values as checkboxes
  (`CheckMenuItem`, the item the menus of the row's choices render too).
  The Environment menu has eleven sections and the Test Config menu two,
  test config and workflow; a list of them all hid the later ones (the
  Workflow heading sat below 37 test configs), so each section is a folded
  row naming its facet and saying what is chosen, "Any", the one value, or
  "2 chosen" with the values on hover (`sectionSummary`), and a click on a
  row unfolds its checkboxes beneath it, folding the row that was open.
  Values that would run past the menu's bottom scroll their row to the top.
  Every row is folded again each time the menu opens. The menu stays open
  until the reader is done. The
  key stops its clicks and its keystrokes from reaching the header, which
  sorts on a click and on Enter (the grid sorts on any Enter that bubbles out
  of a header, so a key that let it through would sort the column every time
  it opened its menu); it is taken out of the header's flow (absolutely
  positioned, with the title container padded to make room), so the label and
  the sort arrow sit as they do in the other headers. The row's three choices
  are not involved: a column's filter is set, shown and cleared in that
  column's header.
- Every token in those three cells is a filter too (`FilterToken`): plain text
  that underlines when hovered, as a link does, and on click narrows each of
  its facets to that value and leaves the other facets alone, so clicking
  "CUDA 13.2" sets `accelerator` and `accelerator_version` and nothing else;
  the header's key then shows it. Tokens have no active state: a filtered
  value is the same in every row, and marking it would stripe the column.
- Where a row leads (`lib/tests/links.ts`): a row's cells follow one rule,
  text that describes the test narrows the list and the test's own figures
  open the test. The case name is a link to the test's page
  (`testPagePath`), bare, so its URL is short and the same from every row of
  the test, as the name is the way in on any list of things; the file and
  the suite beneath it search. The Health block, or the word of a healthy
  cell, and the Mean Passed Duration figure are evidence links
  (`testRunsHref`): a reader who clicks "Failing 92%" is asking to see the
  failures, so the link opens the test's page on the list's window and code
  sources, which the figure was counted over, with the row's configuration
  named (`environment=` and `env_vars=`, the row's catalog ids), which the
  grid marks among the others; the page's own defaults are left off, as
  the page leaves them off its own URL. Narrowing the list by status stays
  in the Health header's key, where the status filter already was. The
  links are real links (`TextLink`, and `CellBlock` given an `href`, both
  on `next/link` with prefetch off): the modifier keys and the middle
  button open a tab, the context menu copies the address, the status bar
  shows where they lead, Tab reaches them and Enter follows. The name and the duration figure are in HUD's link blue
  (`--link-color`, the color of the links in HUD's other tables, following
  the theme's mode), so a reader sees at a glance what can be followed; a
  first version kept them in the text color and the user asked for the blue
  (2026-10-29). The Health block keeps its hue's ink and the healthy word
  the muted text around it, so the Health column stays about status: HUD's
  global stylesheet paints a grid cell's links blue with a rule the table's
  own restates and outranks, `color: var(--cell-link-color, var(--link-color))`,
  and those two name their color in the variable (`TextLink`'s `tone`,
  `CellBlock`). The links announce themselves on hover with a
  full-strength underline in the text's own color, where the text that
  filters underlines in the disabled grey: the one hover says the table
  narrows, the other that the page changes. The whole row is not a link:
  the cells are copyable, and a row click would turn the first click of a
  double-click into a navigation; nor is there a hover-revealed arrow,
  since faint affordances failed in the headers. The Health tooltip ends
  with where a click leads.
- Every cell's text can be selected and copied, the text that acts included:
  a drag across a token, a file, a suite, a Health block or a link selects
  it like any other text, and the click that ends the drag does nothing
  (`endsTextSelection` in `lib/tests/selection.ts`, which `TextButton`,
  `TextLink` and `CellBlock` consult; a link prevents its default then), so
  the table does not reload, and the page does not change, under a
  selection the reader just made; a plain click, or Enter or Space on a
  control, still acts. The filtering controls are spans with the button
  role, not `<button>`s, whose text not every browser lets a reader select,
  and they override MUI ButtonBase's `user-select: none`; the links are
  marked not draggable, since dragging across a link drags the link in most
  browsers, and set `user-select: text`, since Chrome lets a selection begin
  inside a link only there (measured 2026-10-29: without it a drag across
  the name selected nothing and the mouse-up followed the link), and the
  case name's link is an inline block, for the Chrome selection reason the
  Name cell notes. Ctrl+C with text selected copies the
  selection; without one the grid copies the focused cell's value (the full
  node id for a Name cell).
- The Name header holds the column's filter the same way the others do: a
  search field (`NameSearch`) in the key style, a rounded square on the page's
  background with a ruled edge, with a magnifier, the text and a clear button
  once there is text, filling the header after the label and the sort arrow.
  The field is an item of the header's title row (the grid's content wrapper
  is `display: contents` in that header), ordered after the arrow, whose
  slot the row keeps whether or not the arrow shows, so the field stays put
  when the header is sorted or hovered; it is 6px from the arrow and from
  the header's edge, where the other headers' keys end. The edge and the
  magnifier take the accent color while the field has focus or text. Keys
  typed in it stay in it: the field stops its mouse and key events, since the
  header around it sorts on click and on Space and moves focus on the arrow
  keys. The field keeps its own text: the page echoes a keystroke back
  through the grid's columns a render late, and a controlled input would be
  reset to the old text in between, so the field remembers what it has sent,
  takes a value that comes back as the echo it is, and follows only a value
  set elsewhere, by a clicked token, the clear button or the URL. It keeps
  focus across the header's re-renders. Enter searches for the field's own
  text at once; Escape clears it. The API matches the text anywhere in the test's node id,
  `file::suite::case_name`, ignoring ASCII case, so what the Name cell shows
  is what a search finds. In the Name cell the file and the suite are
  searches too (`TextButton`, which `FilterToken` is built on): a click puts
  that text in the field and searches at once, as a token click sets a
  header's filter; a drag across them selects their text instead.
- Sorted by environment, a page runs through each environment's rows in turn;
  all but the first row of a run have their environment set one step softer
  (`repeated`), so the first row of each run stands out and the rest recede.
  Only the page on screen is compared, so the first row of a page is never
  softened.
- Color is not used for accelerators or vendors: the table carries emphasis
  by text color alone and keeps hue for status.
- The page computes the grid's row count itself (`pageCounts`): a controlled
  `rowCount={-1}` can never be corrected by the grid, which then says "more
  than" forever and keeps next enabled on empty pages.
- The page is one fixed-width column, centered (`PageColumn`, which the
  test page shares), so the table does not stretch with the window: as wide
  as the table with every column at its width (`TESTS_TABLE_WIDTH` in
  `lib/tests/layout.ts`, with the column widths, the Name column at its
  480px minimum), so at full width the table is whole and never scrolled
  sideways. The widths are
  budgeted to fit a 1920px display: 1905px after the scrollbar, less the
  body's 5px padding and the layout's 2px margin each side, the column's
  16px padding each side and the table's border, leaves 1855px for the
  columns, and they sum to 1840. The table is
  set like a typeset list: a 1px border in HUD's shared `--table-border-color` (set for
  both modes in `globals.css` and drawn by HUD's other tables; the grid's own
  border color darkens the divider and vanishes on the dark background)
  around the grid's rounded corners, compact rows, hairlines in the palette's divider color
  between rows, no vertical lines in the rows, and emphasis carried by text
  color. The header is a band in the grey of the hub's pills (`headerBandColor`), clipped
  above by the box's rounded corners and square below so the first row's
  hairline meets it flush, with bold uppercase muted labels at the grid's own font
  size (0.875rem, as in HUD's other tables) and the
  grid's own short separator between columns. The keys set on the band and
  the controls of the hub's row share one edge and background
  (`headerKeyColors`), so the page's controls read as one system. Row and header heights are set in pixels, not through
  the grid's `density` setting, which multiplies whatever it is given by a
  hidden factor (`lib/tests/rows.ts`). A row is at least 44 (`minHeight` on
  its cells, which have 3px of padding above and below), which holds the
  duration cell's two tight lines with a little air and the Health cell's
  block, 37px then, exactly, and grows to hold a name that wraps onto more
  lines: `getRowHeight` returns `"auto"`, so the grid measures each row, and
  `rowHeight` (44) is what it assumes for a row it has not measured yet. The
  Last run cell is a flex cell for that reason too: a text cell would set
  its label at the top of a grown row. The header is 44
  (`columnHeaderHeight`) and holds its two-line label the same way, and grows
  by the rows of name-filter chips the Name header's search field holds, 22px
  each, while the URL carries exact name filters. The separator is a grey two
  steps off the band in each mode: the
  divider color is for lines on the page background and disappears on the
  band in dark mode. Column resizing is off, so the separator is only a
  divider. Every header and every cell is left-aligned, the figures too, so
  each column reads down one edge from its label; a right-aligned label would
  also jump, since the sort arrow takes no width until its header is hovered
  or sorted, so a label set against the right edge moves left to make room
  for it, while a left-aligned one stays put and the arrow appears after it,
  as in HUD's other tables. The Name cell (`TestName`) is two lines like
  the cells beside it: the case name full strength, since it is the test,
  over the file and suite leading up to it, muted and at caption size, with
  the `::` separators more muted still; a module-level function has no suite,
  and a name with only one part has no subtitle. Nothing in it is cut off:
  the column is 480px at least, about 60 characters of case name over 70 of
  file and suite, and a longer line wraps and its row grows with it. A name
  has no break opportunities of its own, so the cell gives it some (`<wbr>`):
  the subtitle may break after a `::` separator, never before one, and the
  case name after any `_` or `/` in it (`breakPieces`), so a wrapped name
  reads as its pieces, `test_compiled_dtensor_op_db_nn_functional_linear_cross_entropy_`
  over `cpu_float32`; only a piece longer than the column breaks anywhere
  (`overflow-wrap: anywhere`), as does a file or suite longer than the line,
  which is rare (114 of 673K files on 2026-10-26, no suite). The file and
  the suite get no `<wbr>` of their own because each must be one text node
  to be selectable: Chrome (156, measured 2026-10-26 with real mouse drags
  over the DevTools protocol) cannot start a drag selection inside an inline
  element with several child nodes when it sits at a half-pixel horizontal
  offset, which the centered page column has at every other window width;
  a single text node, a block, and offsets of .25 or .75 are fine. The parts
  that are searches run on over lines as text does (`TextButton`'s `wrap`):
  all of `TextButton` is spans with the button role rather than `<button>`s,
  which are one box however they are displayed, center what wraps inside
  them and push the separator onto a line of its own. The tooltip has the
  whole node id, to copy. Last run is set in tabular numerals. The
  band is painted on `.MuiDataGrid-columnHeaders` with the header cells and
  fillers made transparent, by direct selectors: MUI X v8 sets the header
  color through a CSS variable from its own style tag, which outranks the
  grid's `sx` class, while the row border color variable
  (`--DataGrid-rowBorderColor`) lives on the root and can be set from `sx`.
- The footer label goes through `localeText.paginationDisplayedRows`.
  `slotProps.pagination.labelDisplayedRows` type-checks and is ignored.
- `LastRun` decides by the viewer's local calendar day (`daySpan` in
  `TimeAgo.tsx`, which the "Updated" caption's phrase shares): "Today" for
  today, the weekday for yesterday through six days ago, month, day and year
  beyond. The label is computed once per timestamp, so a page left open past
  midnight keeps saying "Today" until the row re-mounts. The tooltip gives
  the elapsed time in the caption's words, "3 hours ago".
- The row (`HubTabs`) is the first thing on the page, and on the cost page:
  the repository's name, monospace and muted, a link to the tests page; a
  short divider; one tab per page the repository has in the hub, Tests and
  Cost, each an icon and a name; and at the right end the page's choices
  (below). The tabs are links (`next/link`), not the tabs of a tab panel:
  each leads to another page, opens in a new tab with the modifier keys, and
  the page's own is `aria-current="page"`. The page's own tab is set in the
  accent as text (`accentTextColor`) over a 3px accent rule on the row's
  hairline; the others are muted until the pointer is on them, when a grey
  rule is drawn out under them. They are bold on purpose, 16px at weight 500
  with a 20px icon: the cost page had no link to it at all, and quieter tabs
  were judged too easy to miss (2026-11-24). A tab leads to its page without
  parameters, so on the tests page the Tests tab is the way back to the
  list's defaults; the page drops text still being typed into the search
  when a tab is clicked (`onNavigate`), so that it is not written into the
  URL after the pause. Until the router knows the repository the tabs are
  inert and a skeleton holds the name's place. A page added to the hub for a
  repository is one more entry in `PAGES`.
- The row is the page's title (Best Practice has the rule). The tabs are
  the row's `nav`; the choices are a group beside it, labelled "Page
  choices"; and ahead of both the row holds the page's `h1`, "Tests of
  pytorch/pytorch", clipped to a pixel: read out and not seen, since the
  page's own tab and the repository beside it say the same to the eye.
  The cost page's is "Cost of pytorch/pytorch". The tabs' line
  is 52px and the row's hairline is its last pixel, drawn by the row
  (`::before`, ahead of the tabs, so the rule of the page's own tab lies on
  it) and not as the row's border: when the row is too narrow for the tabs
  and the choices on one line, the choices drop under the tabs, still
  against the right end, and the hairline stays under the tabs. Measured
  on 2026-11-24: on the page's defaults the two share the line from a
  window of about 840px; with the 12-hour window, whose label is the
  longest, and every code source and language chosen, the widest the
  choices get (686px), from about 1110px. Narrower still, the
  choices wrap among themselves.
- The page's choices (`TestsChoices`) are the three that apply to the whole
  table, the window, the code sources and the languages, set in the row as
  three controls (`HubSelect`): "Window 3 hours", "Ran on main", "Language
  All". Each says what it chooses, muted, then the choice, a step heavier,
  and a chevron, in a 32px key on the page's background with the header
  keys' ruled edge (`headerKeyColors`), lifted off the page by a faint
  shadow; while its menu is open the edge takes the accent and a ring of
  the accent's wash. Until 2026-11-24 the three were grey pills inside a
  title sentence, "Tests that ran within the last 12 hours on main in all
  languages", and set in the heading's own type they were easy to miss. Of
  the forms a mockup tried, the sentence with bordered controls, segmented
  buttons with every option on show, and named dropdowns in a row of their
  own or on the tabs' line, the last was chosen. The row holds only what
  applies to the whole table; what narrows a column is in that column's
  header. The values, their labels and the defaults are the options'. The
  window's menu is one list and closes on a choice. The other two are
  checkboxes (`CheckMenuItem`) and stay open, each under a line that says
  how its choices combine: "One or more" for the code sources, whose last
  ticked source cannot be unticked, since the API requires one
  (`required`), and "None chosen means all" for the languages, which read
  "All" with none ticked (`languagesPhrase`). That line is the menu's
  description (`aria-describedby`), not one of its items. A menu hangs from
  its control's right edge: the controls are set against the row's right
  end, so that edge stays put while a choice makes the control wider or
  narrower under the open menu, where the left edge would slide away from
  the menu's. A control's name is its words, with no `aria-label` in their
  place. When a menu opens, the keyboard is on its first item that can be
  pressed, in the window's on the choice in force: `CheckMenuItem` takes
  the focus MUI's list hands its first item, without which a menu of
  checkboxes opened with the focus on its frame, where the arrow keys do
  nothing, and takes it only as it mounts, so that ticking a second code
  source, which frees the first, does not pull the focus back to the first.
  Until the options arrive three placeholders hold the controls' places, as
  wide as the controls are on the defaults (146, 126 and 128px), and the
  table shows its loading state. The key's frame is shared
  (`hubKeyFrameSx`: its edge, corners, fill, lift, font, the ring while its
  menu is open and the edge under the pointer; all but its padding and its
  focus ring), as are its room, its icons and the weight of what it holds
  (`HUB_KEY_PADDING`, `HUB_KEY_GAP`, `HUB_KEY_ICON_SX`,
  `HUB_KEY_VALUE_WEIGHT`), so the cost page's rates control, a split button
  of actions rather than a choice, looks as a choice does without copying
  its styles. A choice that can be long (a set of workflows) ends in an
  ellipsis past 240px (`displayMaxWidth`), as the rates control's file name
  does, and an option's second line wraps at 320px.
- The band (`ViewBand`) sits between the row and the table: the options'
  views as cells side by side in one frame, the table's border around them
  and hairlines between them (each cell's shadow, cast into the 1px gap of
  the grid, so a last row with fewer cells needs no filler). Six across from
  the `lg` breakpoint, three from `sm`, two below. A cell is one button, the
  whole of it the target, and two lines: the view's name, with a dot in the
  hue of each status the cell is about, the ones its figure counts or its
  view narrows to (`viewStatuses`, `STATUS_HUES`: two for Unhealthy, failing
  then flaky, one for each view of a single status, none for Slowest and
  Most CI time); under it the view's figure, 19px and bold, with its caption
  beside it on the same baseline; and beside both lines, centered on them,
  a small button that says what a click does, "Show ↓". The drawn button is
  the cell's own face, not a second control: it is `aria-hidden`, and the
  cell says its state with `aria-pressed`. Cells without it did not read as
  something to click (2026-11-24). The two lines are 18 and 26px whatever
  they hold, so the band is 63px with its frame and nothing below moves
  when the cells or their figures arrive; six placeholder cells hold its
  place before the options do. Until 2026-11-24 a cell was three lines, the
  figure at 28px over the caption, and the band 100px: the cells were
  judged too big. With the title sentence gone as well, the table starts
  112px higher, 189px under the top of the row where it was 301px. The
  caption has what the figure and the button leave of the second line and
  ends in an ellipsis when that is too little, as the slowest test's name
  does at any width. The button keeps its word while the cell, inside its
  padding, is 250px or wider (`WORDED_ACTION_MIN_WIDTH`, a container query
  on the cell): beside the worded button and its gap, 70px, that leaves
  180px, which holds a four-digit count (46px), the gap (8px) and the
  longest caption, "pull and trunk, 12 hours" (125px). In a narrower cell
  the button is its icon alone, a 24px square. Measured on 2026-11-24 on
  the page's defaults: at 1920px a cell is 306px and nothing but the
  slowest test's name is cut; six cells keep the word down to a window of
  about 1720px; without it every caption fits down to about 1450px; and at
  1280px, where a cell is 202px, the three longest captions, "pull and
  trunk, 12 hours", "failing or flaky, 3 hours" (119px, cut by 4px) and "of
  tests, all attempts", end in an ellipsis. The band
  replaces a row of chips that sat on the caption's line. How a band looks,
  its frame, the cell's grid, its name, figure and caption, the cell's
  tooltip and the placeholders, is `FigureBand`, which the cost page's facts
  share (`FigureCell`, a cell to read rather than press); `ViewBand` adds
  the drawn button, the status dots and the marking.
- The marked cell (URL and state says when a cell is marked) is marked as a
  whole, not by its button alone: a wash of the accent over the cell, as
  strong as the theme makes a selected item (`action.selectedOpacity`, 0.08
  in light mode and 0.16 in dark, and `hoverOpacity` more under the pointer);
  a 2px accent rule along its foot; its name in the accent as text; and its
  drawn button filled (`accentFillColor`), reading "✓ Showing". Under the
  pointer or the keyboard's focus that button reads "× Clear", which is what
  the next click does, but not straight after the click that chose the view,
  while the pointer is still on the cell: "Clear" there would read as if the
  click had done nothing (`fresh`, forgotten when the pointer or the focus
  leaves the cell; the cell has the `ViewBand-swaps` class while its button
  swaps). The two faces are stacked in one box, so the cell does not move
  when one gives way to the other. The defaults' cell, the first, is the
  exception: marked, it has nothing to clear, so it keeps reading "Showing",
  has no "Clear" face, does not darken under the pointer and shows the
  default cursor. The pointer's styles apply only where a
  pointer can rest (`@media (hover: hover)`), so a touch does not leave a
  cell looking hovered. `test/tests/viewBand.test.tsx` measures the colors
  on the page and on the wash in both themes, HUD's own dark palette
  included: the accent as text reads at 5.1:1 or better on both and at 4.6:1
  or better on the wash under the pointer, where the accent itself would
  read at 4.2:1 on the light wash and 4.1:1 on the dark one; white on the
  button's fill reads at 4.6:1 in light mode and 6.1:1 in dark, where the
  fill is a step darker than the accent, on which white would read at 3.3:1.
- A cell's figure comes from `GET /api/tests/summary` (`useTestsSummary`,
  `lib/tests/figures.ts`): one figure per view, read over the row's window
  and languages, a view's own window standing. A count is of the list's
  rows, one per test, environment and test config, not of tests, and the
  cell's tooltip says so in words after the view's description, which is
  where a view's caveat goes: "20 rows in the last 3 hours, one per test,
  environment and test config." The hours there are the figure's own
  (`window` of the figure), which for the first cell and Blocking
  viable/strict are their views' whatever the row says, and their captions
  say so too. A figure is of the rows its view lists,
  except the first cell's: its view lists every row and its figure counts
  the unhealthy ones, failing or flaky, the rows that table begins with,
  which its description says. The Slowest cell's caption is the slowest
  test's case name, monospace, with the whole name in the tooltip; Most CI
  time is in whole hours from ten hours up (`totalDurationLabel`). A count of
  none is muted and its dots grey. While the figures are on their way a
  skeleton holds each figure's place; if they fail, each cell shows a dash
  and works as before, and an alert above the band says "Could not load the
  figures" with a Retry. The figures never hold the table up. The page asks
  for them once per window and choice of languages and SWR keeps them, so
  choosing a view asks for nothing; and once more when the table comes to
  show a later health refresh than the figures were read at
  (`figuresBehind`), so that a count and the rows under it are of the same
  data. The API keeps a figure for one health refresh, so the answer to that
  second request is never one from before the refresh.
- "Updated n mins ago" (`Updated`) is the table's caption: right-aligned
  just above the grid's top-right corner, in the secondary color, inside
  `TestsTable`, which has the listing's `refreshed_at`. The caption's line
  and type are `Caption` (`CaptionLine`, `CaptionText`), which the note
  under the cost page's facts band shares. It has the line
  between the band and the table to itself: a summary of the sort and the
  filters beside it, and a Reset button, were tried in mockups and left out
  (2026-11-24). The headers say what is sorted and filtered, and the Tests
  tab leads back to the defaults. It counts from the
  `refreshed_at` of the page's last fetch (`useTimeAgo`) and re-renders every
  ten seconds; its tooltip gives the exact time and the fifteen-minute
  refresh cadence. The page does not poll, so the count grows until a sort or
  page change fetches again. A skeleton as wide as the label holds its row
  before the first page arrives, so the table does not move when the label
  appears.
- "Loaded in 5.2 s" (`LoadTime`) is the caption that closes the table:
  right-aligned just below the grid's bottom-right corner, under its footer,
  set like "Updated". It says how long the page shown took to arrive, from
  asking `GET /api/tests` for it to the decoded response, the waits and
  attempts of a request asked again included: `useTestsListing` times each
  request with `performance.now()` and keeps the time with the page in its
  cache, so a page returned to says what its request took, not that it came
  from the cache. The tooltip gives the exact figure and, from the page's
  `query_duration_ms`, what of it the API spent in the database. A skeleton
  as wide as the label holds the row while a page is on its way, so every
  sort, filter, search and page turn clears the label and fills it in again
  when the new page arrives, and nothing below the table moves; a page that
  failed leaves the row empty.
- The page owns the data: `useTestsOptions` in `lib/tests/` fetches the
  options once, and `useTestsListing` holds the paging state and the request
  and hands one page to the table, which shows its rows and its refresh
  time. The listing fetches with its own `AbortController`, not SWR: another
  page, another query or a keystroke in the search aborts the request on its
  way and drops its answer, so a reader never waits on a load they have moved
  on from. Between pages of one query the rows already shown stay under the
  grid's progress bar; a new query, or text still being typed, shows nothing
  but the grid's loading skeleton, since the rows no longer answer it. Pages
  fetched under one page load are kept by URL, so a page returned to, or a
  search retyped, shows at once. A list request that fails in a way that may
  pass on retry, the connection dropped or the server answering 5xx, is asked
  again after one second and once more after three (`RETRY_DELAYS_MS`), the
  grid keeping its loading state; a 4xx is the API's verdict on the request
  and shows at once (`mayPassOnRetry` in `lib/tests/request.ts`, the one
  retry rule every hook of the hub applies, beside `requestJson`, the one
  request the listing and the test page share, whose error carries the
  status, the API's text and its code). Once the retries are spent the API's
  error text shows
  above the table with a Retry button (`LoadError`) that asks again. A
  failure of the options request shows the same way and leaves the list
  unrequested; SWR asks again three times on its own, five seconds and more
  apart, and after that only the button does.
- Health (`Health`, with `lib/tests/health.ts`, `lib/tests/blockColors.ts`
  and the row geometry in `lib/tests/rows.ts`), right after the name, is in
  the two voices of the cells beside it: the status word, with the failure
  rate when there is one to tell, "Failing 92%", over the counts behind it,
  "36 of 39 runs · 124 skipped". The word is the API's `health.status`,
  labelled by the options (`statusLabel` raises the first letter of the
  running-text label), so the cell, the header's filter and the sort cannot
  disagree about what is failing. The API says failing when some run's last
  attempt failed (`failed_runs` exceeds `flaky_runs`), flaky when every
  failing run passed on retry, healthy when none failed, and skipped when
  there are no runs: the health table lists a configuration only once
  something ran or was skipped, so there is no "never ran" (live on
  2026-10-25 no window held a row with neither). The header's tooltip says
  what each word means, one per line (`ColumnTitle` keeps a description's
  line breaks). The rate is the API's `failure_rate`, runs with a failing
  attempt over runs, flaky ones included, so it agrees with the counts
  beneath it (`rateLabel`: whole percents from 10% up, one decimal below,
  "<0.1%" under that). Failing, flaky and skipped are blocks: a pale
  background of their hue holding the word, the rate and the counts in a
  dark shade of the same color, red, yellow and purple (`hueColors`: GitHub's label colors in both modes, since the theme has neither yellow nor purple and its warning orange would read as a fourth thing beside the red). The two-line cells, this one and Mean Passed Duration, share their lines (`CellLines` in `CellBlock.tsx`: a lead line over a smaller muted caption); this one sets them in a frame that is plain (`CellFrame`) or a block of a hue (`CellBlock`), the frame being the cell less a 3px margin on every side (the Health cell pads its sides by `CELL_VERTICAL_PADDING` instead of the grid's 10px, and the cell's content stretches to the row), so every block in a normal row is the same size and
  a block in a row that a wrapped name has grown is as tall as that row; the
  frame pads its text by the remaining 7px, so the text starts where the
  other cells' text does, and is rounded like the header's keys (6px).
  Healthy is plain muted text in the same
  frame, the unremarkable case the blocks stand out of. The block, or the
  healthy word, is the row's evidence link to the test's runs (above);
  filtering by status is the header's key, which offers all four. The
  tooltip lists every count and rate
  (`DetailList`, which the Environment tooltip shares) and ends with where
  a click leads. The header sorts
  worst first by what makes a test unhealthy: the status first, since a
  failure that survives its retries makes CI red while flakiness only costs
  retries; then the failure rate the cell shows; then how many runs failed;
  then the newest failure first, so among the single-run "Failing 100%"
  rows a failure an hour old outranks one from the morning; then the skip
  rate and the mean passed duration, which only the healthy rows reach,
  since every failing or flaky row has a failure time and those rarely tie:
  among healthy tests the mostly skipped come first, then the slowest.
  Ascending is healthiest first. The API puts skipped configurations, which
  have no status rank and no rates, last either way. This chain, worst
  first, is also the page's default sort, with the 3 hour window (12 hours
  from 2026-10-26 until 2026-11-24, 7 days before), so a
  fresh page opens on what is failing now: live on 2026-10-26 (main, 12
  hours) that was 20 failing and 32 flaky configurations before the first
  healthy row, where 7 days showed 137 failing of which 117 had not failed
  in the last 12 hours; live at 01:00 UTC on 2026-11-25 (main), 3 hours
  showed 18 failing and 55 flaky configurations where 12 hours showed 40
  and 139. The 3 hours are the user's (2026-11-24) and are the API's own
  default (`DEFAULT_WINDOW`), which the page reads from the options, so a
  `GET /api/tests` or summary call that names no window changed with the
  page; a workflow that last ran more than 3 hours ago, as a periodic one
  may have, is in a wider window. Live on 2026-10-25
  (main, 7 days) a consistently flaky test reads "Flaky 100%" over "31 of 31
  runs", every first attempt failed and every retry passed, and a mostly
  skipped one "Failing 100%" over "1 of 1 run · 62 skipped", which is why
  the counts sit under the rate.
- Mean Passed Duration (`MeanPassedDuration`) is set in tabular numerals,
  left-aligned like every cell: the mean of the passed runs in the largest
  unit it fills
  (`durationLabel`: "625 ms" under a second, then "12.7 s", "32.3 min",
  "1.5 h", rounding up into the next unit rather than saying "60.0 s"), full
  strength, over the number of passed runs it averages in caption-size muted
  text, with the mean to the millisecond ("12,695 ms") as the tooltip. The figure is the row's evidence link to the test's runs (above), where the time bar times them; the dash is not. The two lines are the Health cell's (`CellLines` in `CellBlock.tsx`) without its frame, placed by the cell's own padding. Coloring slow means by tiers (yellow over 10 minutes, orange over 15, red over 20, in the Health cell's blocks) was tried on 2026-10-25 and taken out again as too much: the figures stay plain. The line heights are tightened to 1.25 so the two lines fit the row, and the
  column is a flex cell (`display: "flex"`): a text cell centers one line
  through its line height and would hang the stack from its baseline. Its
  label is too long for one line of a column as narrow as its figures allow,
  so that header alone is set on two lines inside the band: a line break in
  its `headerName`, kept by `white-space: pre-line` on its title. A label
  left to wrap on its own would fill the header's width and push the sort
  arrow to the far edge; broken by hand it is only as wide as its longer
  line, and the arrow follows it as in the other headers.
- Numbers are set in English like the page's sentences, digits grouped in
  threes with commas ("12,695") whatever the viewer's locale
  (`integerLabel`); only times follow the viewer's zone.
- A null `last_run_at` renders a muted dash; a null
  `mean_passed_duration_milliseconds` renders one over "0 passed runs", which
  says why there is no mean.

## Test page

`/tests/[organization]/[repo]/test/[test_id]` is one test's page, under its
repository's list, addressed by the API's stable test id, the `test.id` of
the list's entries. It keeps the rules above: nothing but `/api/tests`
endpoints, types only from `lib/api/`, the theme's colors, logic in
`lib/tests/` (`lib/tests/header.ts`, tested in `test/tests/testPage.test.tsx`).
It shows the test's header, where it lives, its name and a few facts, and
the grid of its runs by commit.

- The data is `GET /api/tests/test/{test_id}`, read by `useTestDetail` in
  `lib/tests/useTestDetail.ts` through the hooks' shared `useApiResource`
  (`lib/tests/useApiResource.ts`, which `useTestsOptions` and `useTestGrid`
  read through too): fetched once per page load through SWR, nothing until
  the router knows the id, and asked again on its own only after a failure
  that may pass on retry (`mayPassOnRetry`). An unknown test, the API's 404
  with the code `not_found`, is a state of the page, not an error, and is
  never asked again; the hook reports it as `notFound`. The page branches on
  the API's code, as the API asks, not on its text.
- The URL names a repository and the page shows only that repository's test:
  a test whose `repo` is another is treated as not found, so a pytorch test's
  id under a vision URL shows no pytorch test.
- The header (`TestHeader`) is three quiet lines over a hairline; hierarchy
  is carried by weight and tone, not size, and code is set in the system's
  monospace (`MONOSPACE_FONT_FAMILY`) at small sizes. A case name at a
  heading size reads as a row of underscores and gives the runner's
  parameters the same billing as the name. Neither the exact node id,
  `file::suite::case_name`, nor the test's id is shown: the breadcrumb and
  the headline carry the one, and the other means nothing to a reader.

  - A breadcrumb (MUI `Breadcrumbs`, monospace at HUD's `body2` size, the
    size of the table's captions, secondary tone, `›`
    separators in the disabled tone): the repository, the file, the suite,
    each a link back to the list (`headerCrumbs`): the repository to its
    tests, the file to the list searched for its path, as a file clicked in
    the Name cell searches, and the suite to the list searched for
    `file::suite`, which the search, matching anywhere in the node id,
    narrows to that suite. A module-level function has no suite crumb.
  - The headline (`TestTitle`, the `h1`): the case name at HUD's `h5` size,
    a step under the list page's `h4`, in one line of two weights. The name
    as declared in the code is at weight 600 with the tracking drawn in; the
    parameters the runner appended follow at weight 400 in the secondary
    tone (`splitCaseName`: the declared name when it is how the case name
    starts, else the whole name, so an unparametrized test or one whose
    declared name is unknown reads whole). Selecting the line copies the
    whole case name. It wraps after a `_` or `/` (`Breakable`, shared with
    `TestName`), and each piece of the parameters is its own one-text-node
    span, for the Chrome selection reason the cell notes. Hovering the line
    tells the two names apart: a tooltip in the cells' style (`DetailList`,
    `caseNameDetails`) lists "Declared name" and "Case name" in full, the
    declared name reading "unknown" when the catalog has none, in a tooltip
    wide enough for a long name on a line or two.
  - A row of facts as pills (`FactPill`): `body2` text in the grey of
    the table's header band (`headerBandColor`), 26px
    tall (`PILL_HEIGHT`), a muted word in title case for what
    each is and then the value a step heavier. They are read, not pressed,
    so they have no hover and no chevron. The language as the options label
    it (`labelOf`, a skeleton until they arrive, the raw value should they
    fail), which is its own word and has no label, marked with a dot in
    GitHub's color for the language (`LANGUAGE_COLORS`, linguist's Python
    blue and C++ pink, typed by the API's languages so a new one without a
    color does not compile; none for `unknown`). The mark is a dot, as
    GitHub sets it, not a tint of the pill: the hub keeps hue for status,
    and a tinted pill would read as one more status. Then "First Seen" with
    the date the catalog first saw the test in the viewer's zone and the
    time of day as its tooltip (`firstSeenLabel`, filled in on the client in
    an effect, as the Last run cell is); and "Owner" or "Owners" with the
    labels of its file. A value the catalog does not have is said rather
    than hidden, so the row always has its three pills: a file without
    owner labels reads "Owner Unknown" and a language the catalog could not
    tell reads "Language Unknown" (the options' own label for it, under a
    "Language" label the known languages do not need, with no dot), the
    word muted so a value that is there stands out (`UNKNOWN_LANGUAGE`, the
    one language value the page spells, and `UNKNOWN_VALUE`).
  - A hairline (`Divider`) closes the header.

  Until the test arrives a skeleton holds each line's place, so nothing
  moves when it comes; with no test to show the headline says "Test" and
  the rest is left out.

- Not found shows a warning beneath the title, "No test in pytorch/pytorch
  has the id 1.", with no Retry: the answer would be the same. Any other
  failure, a malformed id (the API's 400) or the server failing, shows the
  API's error text with a Retry button (`LoadError`), as the list page does;
  a failure of the options has its own Retry, which asks the options again.
- The page is set in the same column as the list (`PageColumn`), so the two
  pages share a measure and a reader moving between them sees the page's
  edges stay put.

- Under the header, the grid of the test's runs (`RunGrid`; the decisions
  in `lib/tests/grid.ts`, the colors in `lib/tests/gridColors.ts`, the data
  in `lib/tests/useTestGrid.ts`, tested in `test/tests/grid.test.tsx`): the
  HUD grid turned on its side for one test, since a grid has no bucket to
  choose, aligns the workflows on the commits they share, and shows the
  lanes that only skip as faint rows. It is set as a table in the list
  table's frame: HUD's shared border around rounded corners, a header band
  in the same grey with the list's column titles (`HEADER_TITLE_STYLE` and
  `COLUMN_HEADER_HEIGHT` in `lib/tests/layout.ts`; Configuration, Outcomes,
  Runs: the cells are the test's runs and the commits are the axis, named
  in the footer; each title's tooltip is its column's description,
  `headerDescriptions`: a sentence, then a legend line per color, Outcomes
  naming the window and saying that expected failures, unexpected passes
  and unknowns are shown but not counted, Runs adding a line about the time
  bar while it is on), its short rule between columns, hairlines between
  rows, and a footer band in the header's grey. The band's right end holds
  the table's choices as keys in the headers' filter-key style
  (`headerKeyColors`, `headerKeySx` in `lib/tests/headerColors.ts`, shared
  with the list's keys):

  - `HeaderSelect` keys for the code sources and the window: the page's
    background with a ruled edge, the choice as text with a chevron,
    "main", "Last 3 days", a menu of one list, the accent edge while open,
    a tooltip naming what it chooses. The code sources key chooses one or
    both (`ranOnPhrase`, the phrase of the list's own control: "main and
    pull requests"), as the list's control combines them: an evidence link from
    the list keeps both, so the grid shows the runs the figure counted,
    and the API takes them comma-separated.
  - An "All outcomes" `HeaderSelect` choosing which outcomes' cells are
    shown, several at once, so a reader can show only the failures: its
    menu lists Failed, Flaky, Passed, Skipped and Other, each led by the
    swatch of its cells, under an item that chooses every one; the last
    outcome chosen cannot be unchosen, so the table always shows something;
    the key reads the one or two shown by name, "Failed, Flaky", or "3
    outcomes", and is filled in the accent while the grid is narrowed, as a
    header's filter key is while something is chosen. Narrowing is the
    page's own (`filterGroups`): the cells of the other outcomes are left
    out, the commits across stay so the axis does not move, each lane
    counts the cells shown and takes its status from them, so the failed
    swatch and the muting follow what is shown, a lane with no cell left
    and a workflow with no lane left drop out, and the order and the labels
    stay; the API is not asked again.
  - A `HeaderCheck` key, "Time bar" (the keys' height, background and ruled
    edge with a small checkbox), turns the time bar off and on, on by
    default, `time_bar=0` in the URL while off; the lanes keep their height
    either way, since the Outcomes column's time line needs the second
    line. With pull requests among the code sources shown the bar is off
    and the key unticked and disabled, its tooltip saying so
    (`timeBarAvailable`, `timeBarShown`):
    a stretch is a sustained change along one line of commits that build
    on one another, which pull requests are not, each branching from main
    at its own point and most running once. The reader's choice stays in
    the URL meanwhile, so main shows the bar again on return.
  - At the keys' left a `HeaderSearch` field (the keys' frame with a search
    glyph, the hash in the monospace, a clear button, Escape clearing too)
    finds a commit by its hash or the start of one, `commit=` in the URL:
    the column it names is banded and its pill pinned in the footer in
    the theme's blue, the accent the keys use, so a pin reads as the page's own mark (an orange pin had hidden the yellow flaky pills and a teal one dimmed the green passes, 2026-10-29); the column under the pointer is banded in orange instead, a transient mark that dims only what is under the pointer, apart from the hover's
    orange and the statuses' hues (`commitSearch`, `pinnedCommitColors`), and
    a hash no column starts with is told so on a small sheet under the key
    while the key is focused or hovered, the key's edge red, "No commit
    starting with 8f3a1 in the last 3 days of main. Widen the window, or
    check the hash." (`commitSearchMessage`, the key labels of the choices
    in force); a start several commits share asks for more of the hash in
    the muted text, and anything but hex digits is refused as no hash. The
    field keeps its own text: it goes out once typing has paused
    (`SEARCH_PAUSE_MS`), and the URL's echo of it is taken as the echo it
    is, as the list's `NameSearch` does, so typing never waits on the URL
    round trip and is never reset by it.

  The choices are read from the URL's `ran_on` and `window` as the API
  spells them and the page's own `outcomes` (comma-separated, in the menu's
  order), `time_bar` (`0` while off), `commit`, and `environment` with
  `env_vars`, the catalog ids of the configuration to mark (`LanePin`, both
  or neither), left off at the page's defaults (main, 3d, every outcome,
  the time bar on, no commit sought, no configuration marked) and resolved
  against the options. The seven are defined once, with their defaults and
  descriptions, as `TEST_PAGE_PARAMETER_DEFINITIONS` in
  `lib/api/tests/pages/parameters.ts`, which `resolveGridQuery` reads the
  URL through and `gridUrlParams` writes it through, and which the OpenAPI
  document lists as the `testPage` operation; the API's `hud_url` for a
  grid request is this page with `ran_on` and `window` and, for one
  configuration asked for by its ids, the mark. The marked configuration is the list's row a reader
  came from, named by its evidence links (`testRunsHref` in
  `lib/tests/links.ts`): every lane of it, one per workflow (`lanePinned`),
  is banded across in the pinned commit's blue (`pinnedCommitColors`,
  the band under the hover's orange) with a 6px strip of the solid blue at
  the table's left edge, and the first is scrolled into view under the
  header stuck to the viewport's top, once per grid and pin and only when
  it is not already in view, smoothly unless motion is reduced, so a
  reader who scrolls on is never pulled back. The strip is a control like
  the badge, click, Enter or Space, that unpins, taking the two parameters
  out of the URL; it is not a filter, since seeing the lane among its
  siblings is the point of the page, though the API could narrow to it. A
  pin that names no lane of the grid shown, the configuration having run
  outside the window or code sources, or its cells being among the
  outcomes left out, is said above the rows in the band and strip, "No
  runs for the configuration you came from on main in the last 3 days.",
  with an Unpin. The window holds jobs, not attempts: the
  API keeps the jobs whose first attempt started in it, with every attempt
  of theirs, as the health table assigns a run to its windows, so a run is
  never cut at the window's start. The grid is
  `GET /api/tests/test/{test_id}/runs?group_by=commit` for those choices,
  asked for as soon as they are known and shown once the test is known to
  be this repository's; a change of choice replaces the URL in place
  (`mergedUrlQuery`, shared with the list page), and the cache shows a grid
  returned to at once. The frame and its header stay while the body
  changes, so the keys never leave under the pointer: the body is the
  skeleton before any grid has arrived, the empty sentence ("No runs on
  main in the last 3 days.", or "No failed or flaky runs on main in the
  last 3 days." while the grid is narrowed), the load error with its Retry,
  or the rows. While new choices load, a progress bar in the theme's blue
  runs under the header band, as the list's grid shows one over its rows,
  and the grid shown last stays beneath it until the new one arrives
  (`keepPreviousData` in `useTestGrid`), since a skeleton's shimmer at every
  change of window is no obvious sign of loading. Under the frame's
  bottom-right corner, "Loaded in 1.2 s" (`LoadTime`, the list's own
  caption, the exact figures and the database's share in its tooltip) says
  how long the grid shown took to arrive, its skeleton holding the row
  while one loads.

  One column per commit the test ran on, newest left, so the latest runs
  stand beside the counts and come first in a reading from the left
  (`columnCommits`; the API lists commits oldest first), each column at
  least `MIN_CELL_WIDTH` (4px) wide: when the commits fit the room after
  the fixed columns they share it; when they do not, the step holds at a
  4px pill and a 1px gap and the plot grows past the room and scrolls
  sideways under the fixed label and Outcomes columns, the newest commits
  in view at first (`columnLayout`'s `plotWidth`; fitted to the room, a
  cell under 3px lost its width to its edge and the whole runs area was
  blank, as every pull request view was and the main view on a 1440px
  screen). The fixed columns are one SVG and the plot another, in a
  scroller whose own scrollbar is hidden, the footer strip's thin
  scrollbar standing for both and the two kept in step on scroll; only
  the columns in view are drawn (a pull request week is some 1,400
  columns), the day marks and the time bar in full, a wide stretch's label
  riding along inside the part of its block in view; a new code source or
  window starts at the newest commits, and a found commit is scrolled into
  the middle of the room. One row per
  workflow configuration, grouped under the workflow's file. Each workflow
  is a
  section: a row in the header band's grey with the file's name in the
  monospace at the `body2` size, so where one workflow ends and the next
  begins is seen as a change of color, the configurations beneath on the
  page background in the caption size. A lane's label is two lines, as the
  list page's Config and Environment cells set the same things
  (`laneLines`, on `environmentTokens` with the options' labels): the
  config, then what torch was built for and ran on, "default · CUDA 13.2 ·
  NVIDIA L4"; muted beneath, the Python and the platform, `Python 3.11 ·
Linux 22.04 · x86_64 avx2 · GCC 11.4`; a one-line label with a single
  distinguishing token had been thinner than the list's Environment column.
  The whole environment, field by field, is in the label's tooltip. Two
  lines make a lane 40px with or without a time bar; a lane without an
  environment keeps one line, 20px, or 26px when it carries a badge, so the
  badge has air (`foldedLaneHeight`, `GRID_SIZES.twoLineLaneHeight`,
  `badgedLaneHeight`). The variables set besides the config are counted in
  a badge at the label column's right edge on the label's last line, "+3
  vars" (`badgeLabel`, `badgeColors`: the header band's grey in a pill, as
  the list page's Config cell counts them; as words on the first line they
  had made the label column 500px wide at the runs' expense and named a
  variable without its value), that a click, or Enter or Space with the
  keys' focus ring on it, opens: the pill's lower half squares off into a
  panel of the same grey hanging from it, the label's width across, its
  top-right corner square where the tab meets it (`panelPath`), that lists
  the variables in full, `PYTORCH_TEST_WITH_SLOW=1`, one a line in the
  monospace between 6px of padding (`labelLayout`: baselines, badge top,
  panel top and height; `laneHeightFor`; `gridRows` with the expanded
  keys). The lane grows downward by the panel and 6px of air while the
  label, the badge, the pills, the time bar and the figures stay where they
  were, so the badge is still under the pointer for the click that folds it
  and nothing a reader is looking at moves; the expansion is the page's own
  state, not the URL's. The run pills keep their height in an expanded
  lane: their height says nothing, and growing them would make the one
  expanded lane's runs read as different from the rest. The hover card
  lists the variables one a line in the monospace, as the list page's
  tooltip does. Groups are worst first (`gridGroups`, the health view's
  statuses from the cells: failing with a failure that stood, flaky when
  every failure recovered, healthy, skipped; a cell folds a job and its
  re-run, GitHub's or a later run of the same workflow on the commit, into
  one sequence where the health table counts each job's run on its own, so
  a configuration whose job failed and whose re-run passed reads flaky here
  and failing in the list's Health column); within a workflow the lanes are
  in label order, the config first, then the environment, then the
  variables (`compareLanes`, numbers compared as numbers), so one config's
  environments sit together where worst first had scattered them. The label
  column is as wide as its longest label once the browser has set them
  (`getComputedTextLength`), estimated before, so no label is cut off or
  runs into the counts; the header's titles and rules follow the same
  measure (`gridColumns`).

  Beside each lane one Outcomes column: its passed, failed and skipped
  cells counted in three fixed slots (`gridColumns`), each count led by a
  swatch in the color of the cells it counts (`outcomeSwatchStatus`: the
  failed swatch yellow when every failure shown recovered) with the figure
  a short gap after it, a zero left blank, so the swatches and the figures
  align down the column and the swatches say what the colors mean; there
  is no legend, since the counts' swatches and the hover card, which names
  a cell's outcome beside its swatch, make one unnecessary. Under the
  counts, on the column's second line, the median window time: the median
  time of the lane's passing cells (`LaneTimes.typical`; the code keeps
  `typical` in its identifiers) with a bar after it that is its share of
  the slowest configuration's (`typicalBarColor`), which is how the
  configurations compare with each other; nothing when nothing passed. The
  figure is left-aligned under the first swatch and the bar a short gap
  after the widest figure in the grid (`estimatedTextWidth`), cut to the
  column's right inset should the figures ever run wide. It is a median
  because that is the statistic the time bar's blocks use, so a lane with
  one stretch shows the same figure in both places, and because a median
  shrugs off the odd slow cell. It is the grid's own figure, not the list's
  Mean Passed Duration, and the two differ: a lane is one calling workflow
  where a health entity spans every workflow the configuration ran in, a
  cell keeps a commit's shards and re-runs as jobs of their own and takes
  their mean, and the health view is refreshed on its own clock (one CUDA
  configuration read 1484 ms as a health entity across periodic.yml and
  trunk.yml where the grid's two lanes read 3029 ms and 1490 ms). The
  tooltip says what the figure is and what the bar compares; the rule
  behind the figure is in `laneTimes`' comment.

  A cell is every attempt of that configuration on that commit, a small
  pill 12px tall (`GRID_SIZES.cellHeight`; `cellRadius`: half its shorter
  side, so a cell taller than wide is a capsule and a thin one nearly
  round) colored by how it ended (`cellStatus`); a run whose first attempt
  ended differently from how the run ended is two capsules with 2px of the
  page between them, the first attempt's status above how the run ended,
  red over yellow for the usual flake (`attemptSplit`, `splitBoxes`,
  `cellParts`, `GRID_SIZES.splitGap`; one pill otherwise: a failure retried
  and failed again, a timeout whose rerun was skipped, since a skip never
  overrides an executed attempt, a run skipped twice). Two capsules rather
  than the attempts banded inside one pill, which were too hard to read at
  the 3 to 5px cells a week of main gives; the cells are 12px tall and the
  bare lane 20px (`laneHeight`) to give the capsules room, 5px each. The
  attempts read are the deciding jobs' alone: a cell's jobs of one name are
  a job and its re-run, one chain; jobs of different names are sibling
  shards, the worst of which decides the cell, and a sibling's run is no
  rerun of another's (`decisiveSequence`, `decisiveAttempts`; two
  inductor_core shards' runs on one commit, a timeout whose rerun skipped
  beside a shard that skipped on its own, had read as one chain, timed out
  then skipped twice). A cell is at least `MIN_CELL_WIDTH` (4px) wide and
  at most 14 (`columnLayout`), the rest of its step a gap of at least a
  pixel; commits that would need a narrower cell scroll the plot instead
  (above).
  The pill is a small pill of its status's hue from the hub's one palette
  (`PILL_COLORS` in `lib/tests/blockColors.ts`, so the grid's cells and the
  list page's Health blocks move together): every hue holds, in each mode,
  the big pill, the Health block (a pale background and its text's deep
  shade), and the small pill, a cell (a tint for its fill, a mid shade for
  its edge, a deeper shade for its fill under the pointer), and the grid
  reads the small one (`gridColors`: failed red, flaky yellow, passed
  green, skipped purple; an expected failure or an unknown is unfilled with
  an edge in the disabled tone). The small fills are the blocks'
  backgrounds, the pale yellow of a Flaky block, the pale purple of a
  Skipped block, except where a few pixels need more color: the failed cell
  is two steps stronger in fill and edge, since at a cell's size the
  block's pale red was mistaken for the skipped purple, and a pass, which
  has no block on the list page, is a pale green, rgb(213, 245, 222), a
  wash of the same strength as the other fills in dark mode (a grey read as
  a run that did not happen; stronger greens overwhelmed the failures).
  Every cell has a one-pixel edge drawn inside its box (`edgedBox`, so it
  does not eat the gap to the next cell), since the pale yellow alone was
  hard to see, in the hue's mid shade (halfway between GitHub's first and
  second steps in light mode, a step short of its saturated mid step in
  dark); the Outcomes swatches and the card's swatch carry the same edge. A
  lane that only ever skipped is muted, so that skipping is seen rather
  than read, and its pills are the height of every other, since a pill's
  height says nothing.

  Under a configuration's pills runs its time bar, which says how long the
  test takes, whether that changed and whether the change held. The
  configuration's passes, oldest first, a run that passed only on a
  retry among them with the time of the attempts that passed
  (`passedEventually`, `passed_duration_milliseconds`: a cell's summed time
  would be the failed attempt's, a 300 s crash against a 1 s pass; the
  field is one run's time, the mean over the sibling jobs that passed and
  over a job and its re-run that both passed, so neither counts twice; the
  card times such a run by the pass and gives the whole on a line of its
  own, "N in all", when it is more), are cut into stretches of one typical
  time (`laneTimes`, `stretches`: the level at a pass is the median of the
  five passes around it, a new stretch begins at the first of six passes in
  a row whose level sits more than 15% off the current stretch's median,
  the difference judged against at least a tenth of a second so that a
  fast test's millisecond jitter is no change (`TIME_FLOOR_MS`), and
  neighbours whose medians end up within 15% are merged closest pair first
  until none are; a first stretch shorter than five passes is folded into
  the one after it, since its level would rest on fewer passes than the
  rolling median every other boundary is judged by, so a lane's first run
  alone never makes a stretch; `TIME_ROLL`, `TIME_THRESHOLD`, `TIME_HOLD`).
  Each stretch is a block from its newest pass's column to its oldest's,
  the oldest stretch at the right end of the bar, labelled with its median
  time, "42 s", the oldest in a neutral grey and the newer ones tinted
  against its time (`stretchTone`, `stretchColors`: within a tenth the same
  grey, slower the failed hue's pale background and edge, faster the passed
  hue's, since slower is the bad news), the change on the stretch before,
  the block to its right, written at the block's left end, "+44% · 1.0
  min", the figure in the hue's ink; a block too narrow for both shows its
  time alone, a narrower one its change alone, a narrower one nothing
  (`estimatedTextWidth`; the time before the change, since the tint already
  says which way a change went). A block with no room for any of it writes
  its label to its right, in the room before the older block or the plot's
  end, with the same order of preference (`stretchLabel`), and a lone pass
  or two make a block at least `GRID_SIZES.stretchMinWidth` wide, a stub
  for the label to follow, the stub reaching rightward under the older
  block, which is drawn over it. The
  pointer on any block outlines the block in its ink and brings the card
  with the stretch's time, its change, how many passes it spans and from
  when to when (`Hover.part`, `stretchAtColumn`), so a stretch too short
  for a label is still read by sweeping the bar; a click there opens
  nothing. A configuration with passes is a 40px lane, its pills on the
  upper row (`laneHeightFor`, `gridRows`, `GRID_SIZES.pillRowCenter`,
  `timeBarTop`). One slow run never makes a stretch, so a stretch is by
  construction a sustained change, and its length says how long the change
  has held: the two things wanted, whether the time changed and whether the
  change held, are facts about stretches of runs, which a graph of each
  run's time would leave to the reader. The hover card gives each run's own
  time in its headline, "Passed · Oct 27, 10:33 AM · 4.2 s", and names its
  stretch, "In a stretch at 1.0 min, +44% on the stretch before".

  Days are marked by a hairline and a label in the footer, "Wed, Oct 28",
  when the day is wide enough for it, weekends by a faint band. The footer
  is its own strip under the drawing, the day labels with a short tick
  where the day changes and the commit pills, and it sticks to the bottom
  of the viewport while the grid runs taller than the screen, as the header
  band sticks to the top with the titles and the keys (`position: sticky`),
  so neither scrolls out of sight; the pointer over the strip still names
  the column under it. While a commit is pinned from the search field the
  strip has a second row, 22px, for the pinned pill, under the day labels
  and the pointer's pill (`footerHeight`, `GRID_SIZES.pinnedRowHeight`), so
  the two pills never cover each other. While the plot is wider than its
  room the strip has a row at its bottom edge, 10px, for the thin
  scrollbar that scrolls the plot and the day labels together
  (`GRID_SIZES.scrollbarRowHeight`), in reach however tall the grid, since
  the strip sticks to the viewport's bottom.

  Every text in the table can be selected and copied, the titles, the
  workflows' names, the labels, the counts and the day labels: nothing sets
  `user-select`, and the SVG's texts select as HTML text does.

  Hovering a column bands it across every lane in a wash of orange and
  names the commit in a solid orange pill in the footer, its short SHA and
  the time of the test's first attempt on it, in dark text, white on the
  orange falling short of the contrast small text needs (a grey band and
  pill were easy to miss; the blue is the pins', which stay, while the
  pointer's mark is transient, so the yellow pills the orange dims are only
  under the pointer). The cell under the pointer grows by 2px on every side
  over its neighbors (`CELL_HOVER_GROWTH`), its fill steps a shade deeper
  than its edge and a ring in the block's text shade, the block's ink,
  surrounds it (`cellHoverColors`), the ring the list's health blocks show
  when hovered, drawn inside the grown box as the edge is, so a split run's
  two capsules grow as two with their gap kept. The plot reaches as far
  past its first and last columns as a cell grows (`PLOT_INSET`: on the
  left out of the gap after the Outcomes column, so the first column stays
  put; on the right out of the columns' room), so a cell at either end
  grows whole: the drawing's edge had cut the newest cell's left side off.
  Hovering a cell opens a
  card above it, or beneath it when the card would climb out of the body or
  under the header stuck to the viewport's top: how it ended ("Flaky" for a
  run that recovered, else its recorded outcome, "Timed out") and when, the
  workflow and lane, then each job of the cell under its name, the jobs
  that decided it first (`cardJobs`), with its attempts in order as pills
  in their outcomes' colors with an arrow from one to the next, "Crashed →
  Passed" (`AttemptPills`, `attemptStatus`, `attemptPillColors`: the health
  blocks' background and ink) and its time when it executed anything, the
  whole spend on a line of its own, "N in all", when it is more than the
  headline's (`cellTime`), and that a click opens the job that decided it
  on GitHub, which it does. A lane with no run on that commit says so ("No
  run shown" while the grid is narrowed, since the run may be one of the
  outcomes left out). The grid is drawn in SVG from the page's own column
  width (a `ResizeObserver`); a skeleton holds its place while it loads, a
  failure is a `LoadError` with Retry, and a grid with no lane says "No runs
  on main in the last 3 days." in the sentence's own words. Not yet done:
  keyboard access to the cells, and the commit's title or a link to its HUD
  page, which the runs tables do not carry.

## Commit page

`/tests/[organization]/[repo]/commit/[sha]` is one commit's page: what happened
to the repository's tests on that commit, built on
`GET /api/tests/commit/{sha}/summary` for its header,
`GET /api/tests/commit/{sha}/jobs` and `GET /api/tests/job/{job_id}`
for its timeline and the counts in its title, `GET /api/tests/commit/{sha}`
for its table and
`GET /api/tests/commit/{sha}/greenlight` for the header's GreenLight pill. It
keeps the rules above: nothing but `/api/tests` endpoints, types and parameter
definitions only from `lib/api/`, the theme's colors, logic in `lib/tests/`
(`lib/tests/commit.ts`, `lib/tests/commitPage.ts`, `lib/tests/timeline.ts`,
`lib/tests/bundle.ts`, `lib/tests/jobName.ts`, `lib/tests/greenlight.ts`,
tested in `test/tests/`),
and the hub's components: the header pieces
(`PageHeader`, `FactPill`), the Name, Environment, Test Config and Owners
columns (`sharedColumns`), the hub's grid (`HubDataGrid`), the Health cell's
block (`CellBlock`), the grid's swatches and attempt pills.

- The summary (`useCommitSummary`), the jobs and their tests
  (`useCommitTimeline`: the jobs endpoint's two `fields`, a request each)
  and the runs (`useRunsListing`) are asked for at once, in parallel. Of the
  summary the
  page asks for the header's fields alone (`COMMIT_HEADER_FIELDS`, the API's
  `fields` parameter): the summary's counts read every run of the commit, a
  second and more on a main commit, and the header waited for them, while
  the jobs' tests hold each job's counts, which add up to the same
  figures (`commitCounts`; 2026-11-17: the header 1.5 s before and 0.33 s
  after, medians of six page loads in turn). The runs come a page of the
  API's largest size at a time, in
  outcome order (the API's `-status` sort, worst first, which the page puts
  before its own), and with the default outcomes the read is pruned to the
  rows of the tests holding a failing row, in under a second. A commit
  GitHub never reported (the API's 404) is a state of the page, not an
  error; a known commit whose jobs hold no run says whether the runs expired
  (`retention_starts_at` against `committed_at`) or have not arrived, and
  shows no table. The jobs' tests say whether any run is held, so both
  notices wait for them. "No test runs are recorded for this commit yet"
  stands under the timeline, where the table would be: the timeline is
  drawn by then, and a notice above it would push it down. A commit made
  before the runs table keeps is not drawn until its tests say it has runs,
  since an expired commit has no timeline, and an empty table keeps its
  skeleton until the tests can say why it is empty. When the summary fails,
  its error shows above the
  table and the runs are listed all the same, since they are separate
  requests (2026-11-02).
- The header (`CommitHeader`): the breadcrumb is the repository, the branch
  (HUD's view of it) or the pull request's number for a pull request head,
  and the short SHA, the page itself, which is not a link. The headline is
  the commit title with its trailing `(#N)` taken off; backtick
  spans are code; a `#N` inside
  the title, as the merge bot's reverts name the reverted pull request,
  links that pull request too (`headline`). The facts are, after
  GreenLight's pill, the pull request and the commit as one pill
  (`PullRequestAndCommit`): the pull request's, "PR #204150" in the facts'
  grey, linking the pull request, for a pull request head and a merged
  commit alike (`commitPullRequestNumber`: the API's pull request, else the
  title's), with the commit's short SHA in monospace set inside its end as
  a chip, linking the commit on GitHub, the full SHA its tooltip. A pull
  request from a fork gets it too: its runs record no pull request at all
  (2026-11-02: 333 of 333 fork heads in two days had an empty
  `pull_requests` array, their ciflow tag pushes included), so the API
  finds it by the commit's SHA through `materialized_views.pr_by_sha` and
  names the fork's branch as Branch. A commit of no pull request, a merge
  bot's revert, has the same pill saying "Commit", the chip its value and
  the whole pill its one link, so the SHA looks the same on every commit.
  Then come the author, when
  it was committed, and on a branch the nearest commits with test jobs
  either way, the older to the left and the newer to the right, each by its
  short SHA, or for a pull request head its branch. A bright orange "Newer
  commit available" pill, shown on a pull request head the pull request had
  been pushed to since, was built and then removed on 2026-11-02 at the
  user's ask; the header has no attention tone.
- The pull request and the commit were two pills until 2026-11-11, the
  pull request's in GitHub's blue since 2026-11-02 (after a muted number
  behind the title and a pill before it). The user: "The PR pill is
  currently blue. I want to make it grey", and asked for the two as one
  pill, "combined + layered". Of four drawn (nested, stacked, two-tone,
  split) they chose the nested one. The blue tone is gone from `FactPill`
  with its one use: color in a header says a status and nothing else. The
  chip (`FactPill`'s `chip`, `pillChipColors`) is the page's own background
  on the pill's grey, the look a header key has on the band, 2px inside
  the pill's end so the two ends are concentric; a faint shadow lifts it in
  the light mode and a faint edge marks it in the dark one. The SHA has no
  word beside it inside the pull request, where it reads as that pull
  request's commit; its link is named "Commit 573c889" for a reader who
  does not see it. The pill holds two links and each answers alone: the
  pointer on the pill's words darkens the pill (`:has`, as `HeaderCheck`
  uses it), on the chip it rings the chip; from the keyboard the pull
  request's link rings the whole pill and the commit's the chip. The chip
  is pressed over the pill's whole height and out to its end, not only
  where it is drawn. The pill is 171px wide where the two were 238px.
- GreenLight's verdict is the first pill of the facts (`GreenLightPill`,
  2026-11-11; first at the user's ask, the first build had it last), from
  `GET /api/tests/commit/{sha}/greenlight` (`useCommitGreenlight`): asked
  for alongside the summary, which it does not wait for, and again each
  minute only while a review is in flight. It is a status pill in the hub's
  hues (`tonePillColors`): a lamp, "Green Light" and the verdict in a word
  or three (`greenlightSignal` in `lib/tests/greenlight.ts`). The colors
  are the user's (2026-11-11). Green is "Approved". Yellow is "Needs human
  review" and "Reverted". The facts' grey is everything with no verdict,
  its lamp hollow: "No verdict", "Unavailable", and a review that reached
  none, by how it ended, "Inference failed", "Inference cancelled",
  "Inference stalled" (in flight for over an hour). Red was built for those
  three at the user's ask and withdrawn within the hour ("the red is
  confusing"): do not bring it back, and a refusal stays yellow, since red
  on this page is a failed test. "Reviewing" is grey too, and its lamp
  alone has color: it pulses from the refusal's yellow to the approval's
  green and back, a second each way, a ring leaving it at each turn (`Lamp`
  in `GreenLightPill`). Two other looks were built first and withdrawn the
  same day: the whole pill swinging between the two colors ("The pulsing
  between green and yellow is actually confusing"), then a green pill with
  the pulsing lamp ("No this is not what I meant. Reviewing pill should be
  grey. But the dot should be pulsating with yellow and green"). Do not
  color or move the pill again. For a reader who asked for less motion
  nothing moves and the lamp is a still yellow dot. What a status means is
  not decided here: the sentence, the reason and the hour after which a
  review in flight did not complete are the HUD verdict panel's own
  (`describeGreenlightStatus`), so the two pages say the same.
- A pull request's head, in a repository GreenLight reviews, has the pill
  whatever the answer (the user, 2026-11-11: "We should include the pill if
  there is no verdict or if the inference failed. We should let the user
  know those information"; the first build had no pill for a commit with no
  verdict or for a verdict that failed to load, and said "Did not complete"
  for an inference that failed). A commit on a branch has none, whatever
  pull request it landed from (the user, 2026-11-17: "we should only show
  the greenlight pill on commits that belong to pull requests", and of a
  commit on main that had landed from one: "That commit is not a PR, but it
  ran in main"). The API answers for such a commit with the verdict on the
  head that landed as it, and the page leaves that to the head's own page:
  of the last 200 commits on main that day 28 had one (14 refused, 9
  approved, 3 with a failed review, 2 reverted), 132 said "No verdict", and
  39 with no pull request said the same. The header knows a head from the
  summary (`pull_request_head`) as the commit arrives, and holds no place
  for a pill that will not come. The verdict is asked for alongside the
  summary all the same: waiting to know would hold back every head's pill.
  A commit with no verdict says "No verdict", and its tray what is known of
  why, from the API's `no_verdict_reason`: GreenLight has no review of the
  commit, or recorded a status HUD does not know (`noVerdictSignal`). A
  verdict that could not be read says "Unavailable", and its tray the
  failure with a Retry (`LoadError`); a refresh that fails leaves the
  verdict it had (`commitGreenlightState`). While the answer is on its way a
  placeholder holds the pill's place (`PillSkeleton`), so the facts after it
  move by the difference in width alone. A repository GreenLight does not
  review gets no pill and no request (`isGreenlightRepo`), and holds no
  place for one.
- The pill is a button (`FactPill` with `onClick`) and opens a tray, where
  the old page has an accordion (the user's ask: "in the old UI, clicking
  it expands it. Think about how we can better present this in the new
  UI"). The tray unfolds from the pill's own footprint and lies over the
  page, so the summary and the table do not move and closing it leaves the
  reader where they were. For a verdict it holds the sentence for the
  status with its reason code; the review's outline, each topic a title
  over its details (`GreenLightOutline` in the tray's dress, so the model's
  words stay the text nodes they are there: never render the message as
  markup); and at its foot the pull request head the verdict is about, when
  the commit shown is the one that head landed as, when the status was
  recorded, the review's job on GitHub and, for a judgement, "Report wrong
  verdict". It hangs from the pill's left edge while that fits the row of
  pills, else from its right, and never crosses the row (`trayPlacement`);
  it is as wide as what it holds, up to 560px, and as tall, and scrolls
  with the page, never within itself. A click on the pill, a click
  elsewhere or Escape folds it; focus stays on the pill, which says
  `aria-expanded`, names the tray and keeps the look it has under the
  pointer while the tray is open. It is closed on arrival whatever the
  status, where the old panel opens itself for an approval: the pill
  already says the verdict. The motion is the Web Animations API's, 300 ms
  out and 160 ms back, the words leaving before the tray folds, and none
  for a reader who asked for less.
- The report button is the one exception to "no `pages/api/` endpoints": it
  is the HUD's own (`GreenLightReportButton`), reused whole with its dialog
  as it is (the user: "You don't need to stylize the report modal"), so
  that both pages file the same report; it reads the reader's write access
  and posts to `/api/greenlight/report`. It shows only to a signed-in
  reader who may file one, as on the old page, so a signed-out reader's
  tray has none.
- The timeline (`CommitTimeline`, its rows in `TimelineRows`, what they are
  drawn from in `lib/tests/timeline.ts`) puts every job of the commit on the
  clock: folded by workflow and by build into ribbons as tall as the jobs
  then running, and a job as a bar, a line of dots while it was queued (the
  wait for a runner, then for its container), blue where a recorded test
  was running (a hue no outcome has, so green says passed alone), hatched
  in a soft pink for the rest of its Test step ("Unaccounted"; the user's
  pick of seven pinks, 2026-11-16, the hatch in the test blue having read
  as test time) and grey for its other steps, a grey well off the one that
  the rows outside an open job fade to (the user's, 2026-11-17: the two
  read as one). A ribbon is to the scale of its own row's busiest minute
  and stands on a base of 2px wherever a job is running, which the
  minute's layers share (`RIBBON_BASE_PX`; the user's pick of four ways to
  show a thin tail, 2026-11-17): with 158 jobs in the busiest minute of one
  commit's first row a job was a quarter of a pixel, and 89 of the 380
  minutes in which a job ran were drawn thinner than half a pixel. A plain
  minimum of 2px drew 206 of those minutes alike, and heights by the square
  root drew a hill of 48% of the jobs at 69% of the height. A job that
  ended before a
  runner took it, cancelled as it waited, is dots from its creation to its
  end and has no running time: waiting for a machine is queue (the user's,
  2026-11-17). A job opens into its test
  files and
  a file's failed, flaky and slowest tests on the same clock, which closes
  in on what is open. An open job's steps are in its own bar: the bar is
  cut where a step that shows ends (`stepCuts`), and on the picked job's
  bar the pointer names the step it is on, on its name the job. That is the
  user's pick of three places for the steps (2026-11-16): a Steps row under
  the job drew the Test step a second time, in the grey of other steps. A
  file goes by its path under `test/` with its
  extension, and a row's outcomes are said by its badges alone: the tracks
  carry no marks for failing attempts (both the user's, 2026-11-16). The
  job's failure line is left to the table (the user's, 2026-11-16).
  Workflows started by anything but a push, a pull
  request, a schedule, a dispatch or a merge group sit under "Bots and
  uploads", outside the clock. A workflow the commit ran more than once has
  a row for each of its runs and for each attempt of a run (the user's pick
  of four ways to tell a re-run's jobs from the jobs they repeat,
  2026-11-17), so a row lists a job once. The rows stand together, the runs
  in the order they began and a run's attempts in order, and each row after
  the first has a grey badge after its name (the user's): "attempt 2",
  "run 2", "run 2 · attempt 2". Of two runs begun within two minutes the
  longer is first, as of any two rows, so where a run was cancelled as
  another took its place the cancelled one has the badge. A workflow whose
  jobs are all of one attempt has none, whatever the attempt's number. In
  the two weeks to
  2026-11-17, 1,849 runs had jobs of a first and a second attempt, and
  9,189 times a workflow had two runs with jobs for one commit: in 4,795 of
  them one run ran nothing, its jobs cancelled or skipped, and in 2,760 both
  ran, started by different events, most often a pull request and a push. A
  workflow with more than eight such rows keeps one row
  (`MAX_WORKFLOW_ROWS`): the workflows that test the commit had eight at
  most, and a workflow dispatched again and again for the commit at the
  head of main had 162 runs on one commit.
  A click picks a row, and the pick shows at
  once, ahead of the URL and the table. While a job is open the timeline
  lists only the way down to the pick (the user's choice of five ways to keep
  the eye on an open job, 2026-11-16): under each row on the way, the row
  that leads on stays and the others fold into one line, "12 other jobs",
  "18 other builds", "Other workflows" and, around an open file, "22 other
  files", which keeps their failed and flaky counts and lists them when
  clicked, until the next pick (`rowsOnWay`, `otherFiles`). The clock stays
  the one clock, closed in on the pick, and the rows outside the pick are
  grey until the pointer or the keyboard is on one, the names on the way
  down still dark. A row clicked stays where it is in the window while the
  rows above it fold, as far as the page can scroll. The hatch is a
  background drawn once (`background-repeat: no-repeat`): tiled, as any
  background is on a box that does not sit on whole pixels, it was drawn
  small and stretched into a smear on the rows of a closed-in clock, a
  quarter of a million pixels wide, by a browser that rasters on the GPU.
- The timeline is drawn from the jobs before their tests arrive (the user's
  pick of three first states, 2026-11-17): the rows, the clock and the
  failed badges at once, every hill and bar in the hub's loading grey with
  its pulse (`Skeleton`'s color and rhythm), the queue's dots faint, and
  every color together when the tests arrive (`Timeline.testsPending`). The
  tests bring what they alone know: how a Test step divides, the flaky
  badges, a job that passed with a failed test, the title's counts, the Job
  header's choices and the tooltips' lines on tests. A hill is one outline
  while it waits, since two see-through bands leave a hairline where they
  meet. The grey is still for a reader who asked for less motion, and once
  the tests have failed to load, when their error stands over the chart
  with a Retry that asks for them alone. On a page left folded no row moves
  when the tests arrive; on a build opened meanwhile a flaky badge can take
  a long name to a second line. The timeline had waited for both reads, and
  the jobs answer in 0.57 s where their tests take 1.3 s (medians of twelve
  requests of each, a commit of 851 jobs, 2026-11-17) and up to ten in a
  busy minute. Ten page loads of that commit before and after, in turn: the
  rows after 1.2 s where the timeline had come after 2.5 s, and the colors
  after 2.2 s.
- The table's title (`CommitTestsTitle`) says what the table lists, "Tests
  in" and the pick by the timeline's own names; the table's top edge is a
  bar of those tests by status and its first row their counts with their
  total at its right, each count a button that lists that outcome alone and,
  clicked again, the usual ones. The bar is NOT to scale: a part's width is
  log10(tests + 1), the user's choice (2026-11-01), and only its tooltip
  gives the true share. Nothing is cut off: the pick's earlier levels fold
  into "+N", and the counts step down in size before they wrap. While the
  table is below the window and the timeline's first row is in it, the
  title docks at the window's bottom edge. The counts are the pick's,
  whatever the search and the column filters narrow the table to: the
  whole commit's are its jobs' added up (`testCountsOf`).
- The table (`CommitTable`) is the hub's grid with one list of runs in
  outcome order, failed, timed out, flaky, passed, other, expected failures,
  skipped, and within each outcome the headers' sort, longest first by
  default; rows of attempts under an expanded run and a "Show more" row are
  rows of the grid too (`commitTableRows`). The Outcome header's filter
  chooses the outcomes listed: passes, skips and expected failures are off
  by default (`COMMIT_PAGE_DEFAULT_STATUSES`), so its key reads active. A
  run is listed once under its own status, so a test failed in one job and
  flaky in another has a row in each, and the title counts both. The
  page asks for the pages after the first by itself, under the table's
  progress bar, while the last row loaded is not of a common outcome
  (passed, skipped, expected failures) and the list holds fewer than
  `AUTO_LIMIT` rows (`autoLoads`; three pages since 2026-11-02, ten before,
  which on a commit that broke trunk meant ten reads of its runs and a
  thousand unvirtualized rows before "Show more"); from a page ending in one of those on,
  "Show more" asks a page at a time, though `other` follows passed in the
  order, so a page ending on an other row resumes the loading. The
  API does every sort; Duration is the run's executed time, skips left out,
  the API's `duration_milliseconds`. The chevron before a name opens the
  run's attempts, lined up with the columns; consecutive attempts with one
  outcome and one first message line, temp paths ignored, share a row
  (`attemptGroups`). The Job header's filter is the timeline's pick by
  another way (`jobFilterOf`): a menu of one choice that lists the jobs with
  tests under their workflows, where a job chosen is picked in the timeline
  too and "Any job" clears the pick. Its choices reach the header past the
  grids (`JobFilterContext`), not as a part of the column: they arrive with
  the jobs' tests, and a new column draws every row of the table again,
  which with 87 rows listed held the timeline's colors back 0.27 s after
  the answer where they now take 0.08 s (2026-11-17). The table stays where
  it is in the
  window while the pick's rows open above it (`useHeldPlace`), and the
  timeline does not scroll to a pick made there. While a list is on its way
  the grid's skeleton rows reach the window's bottom from their first
  render; with fewer, a page scrolled down to the table was too short to
  stay there and was scrolled back.
- The URL keeps the view: the timeline's pick (`workflow`, with `run_id`
  and `run_attempt` where the workflow has a row for each, `build`,
  `job_id`, `file`, `suite`, `case_name`), `search`, the column filters
  named as on the list (`owner`, `test_config`, `workflow_path`, the
  environment facets), `status`, repeated once per outcome as the API's is
  and left off while it is the usual list (the problems for the whole
  commit, every outcome for a pick), and `sort`, defined
  in `lib/api/tests/pages/parameters.ts` and
  documented by the `commitPage` operation; defaults are left off and
  changes replace the entry in place, read from the state in force when the
  change is made, so a filter chosen during the search's pause is kept.
  Expanded attempts are not kept, and another commit starts them over.

## Pull request page

`/tests/[organization]/[repo]/pull/[number]` is a way to a pull request's
newest commit: it asks `GET /api/tests/pull/{number}` for the pull request's
newest head (`usePullRequestHead`) and opens that commit's page in its place
with `router.replace`, so the browser's back button skips it. A link to it,
unlike a link to a commit, stays current as the pull request moves. It keeps
the rules above: nothing but `/api/tests` endpoints, its logic in
`lib/tests/pullPage.ts`, tested in `test/tests/pullPage.test.ts`.

- The commit page's parameters in its URL are passed on, read and written as
  the commit page reads and writes them (`pullPageTarget`), so
  `/tests/pytorch/pytorch/pull/203277?status=passed` opens the newest commit
  listing its passes.
- Until the head is known the page shows the commit page's own loading
  header (`CommitHeader` with no commit), so the commit page arrives without
  a jump.
- Each visit asks afresh, in an SWR cache of its own (`VISIT_CACHE`, an
  `SWRConfig` provider around the page). From the shared cache a later visit
  in the same tab got the head the first visit found and opened it at once,
  since SWR shows a cached answer first and asks again only on the next
  animation frame, though the pull request may have moved on since (found in
  review, 2026-11-05).
- The head is HUD's, not GitHub's: the head the pull request's latest record
  names, corrected when that record fell behind a push (the API README's
  [Pull requests](../../app/api/README.md#pull-requests)). A push that has
  not reached HUD yet, seconds old, is not seen, and the page opens the head
  before it.
- A number HUD has no pull request record for shows a warning under the
  headline "Pull request #N", with no Retry; any other failure, a malformed
  number among them, shows the API's error with a Retry (`LoadError`).

## Cost page

`/tests/[organization]/[repo]/cost` shows where a repository's test-job
runner-hours go and how they changed between two periods, summed in the
browser from `GET /api/tests/cost/trend`, `/scope`, `/series`, `/owners`,
`/cases`, `/coverage` and `/coverage/jobs`, and the last 7 days (`window`) of
`GET /api/tests/cost`. The API README's [Cost](../../app/api/README.md#cost)
section has the method. The old `/cost/v2` path redirects here with its
query.

- The hub's row (`HubTabs`), Cost its own tab, is the title (Best Practice
  has the rule). At its right end are the page's choices, as the tests
  page's are. Split by (`AttributionSelect`), a `HubSelect`, chooses how
  each test job's runner time is split among its test files, and every
  request it moves carries it (`attribution`): Occupancy or Test ratio, each
  explained in the menu, which marks each view's default. Overview
  defaults to Occupancy, Growth to Test ratio (steadier day to day); each
  URL leaves its default off, and a choice is a new history entry. On
  Growth it replaces the read-only "push:main · per commit" key, now the
  band's note, and a new split drops the typed baselines, as a new owner
  does. The workflow scope (`WorkflowsSelect`) is a `HubSelect`,
  "Workflows All": All, the API's presets, each with its workflows under its
  name ("PR Critical Path", "pull + trunk"), and, while the URL holds a set
  the workflows card ticked that is no preset, that set: the key shortens it
  ("Workflows pull + trunk + 3 more", cut with an ellipsis past 240px), and
  the menu lists it last and chosen as Custom with every workflow under it,
  where choosing it keeps it. Every other choice writes the URL's
  workflows, a new history entry, as the card's keys do. The presets'
  descriptions stay on the card's keys. Until the 7-day answer brings the
  presets a placeholder holds its place (132px, estimated rather than
  measured); if that answer fails, All and the URL's own set are offered,
  and the menu drops its hint about the workflows card, which is not drawn.
  The select says the scope, so no fact repeats it.
- The rates control (`RatesControl`) is a split button in a key's frame
  (`hubKeyFrameSx`: the edge, corners, fill, font and hover of the choice
  beside it), so it says what to do and looks as the row's choices do:
  Download rates, a link to the internal rates file (a new tab; Meta
  employees; HUD never fetches it), a rule, then Add rates…, the file
  picker. Each part is a link or a button of its own with its icon, a wash
  under the pointer and the keys' focus ring, and its tooltip says what it
  is for: "Price runner-hours: rates.json + optional rates.meta.json · This
  tab only · never sent · reload clears". Once rates are loaded
  the second part names the rates.json, a step heavier and cut with an
  ellipsis past 240px, and what it holds, muted ("4 weekly periods");
  pressing it replaces the files, its tooltip has the set in full (its
  days, meta file, provisional periods and basis), and ✕ beside it clears
  them. Format, beside the button, opens the file format, a dialog (a
  popover with the dialog role and a name) with the two example files.
  While files are dragged over the page the frame is lit, edged and ringed
  in the accent as a key is while its menu is open, and the second part
  reads "Drop rates files to load". A rates.json (with its optional
  rates.meta.json), picked or dropped anywhere on the page, is read in the
  browser into the page's memory: never sent, stored or put in the URL, and
  a reload drops it
  (`lib/tests/cost/ratePeriods.ts`). Files that cannot be read are said in
  an alert under the row (`RatesError`), as a choice that fails to load is
  on the tests page (`LoadError`), with Dismiss in place of Retry and the
  loaded rates kept. Each UTC day is priced by the rate period covering it,
  and only the days the file lists are priced: a day in none (a hole, or
  before the first or after the last period) reads as no rates, never $0.
  To price recent days the file must list a period for them, which its
  meta may mark provisional. The API holds no prices.
- Headline facts (`PageFacts`): a band of figures (`FigureBand`), as the
  tests page's starter queries are, of cells to read (`FigureCell`):
  Annualized, Per day and Per commit runner-hours (or $) and the share
  Attributed to owners over the last 28 whole days, then the PR update and
  merge signals of the 7-day answer (pull and trunk on pushes to main). Each
  is a name, a figure and a caption: "Per day · 41.6K · runner-hours a
  day", "$83.2K · a day" in $, "84% · of runner-hours", "1.2 h · median
  pull run" with the duration's unit set small as the tests page sets one.
  A blank figure is a dash and its caption says why ("no rates", "no data",
  "no runs"); a figure with fewer priced days than days is marked ≈. Each
  cell's tooltip says how it is counted, in at most three lines. While the
  trend loads each fact's figure is a skeleton under its name and beside
  its caption, and while the 7-day answer loads its two signals' cells are
  held whole, so the band has its six columns before the answers as after.
  They follow the workflow scope only, never the trail or A/B, as the note
  under the band at its right end says ("Last 28 days · signals last 7 days
  · A/B picks don't apply"), where the tests page has "Updated", from the
  same caption pieces (`FigureBandNote` on `Caption`); while the trend loads
  a skeleton about as wide as that note (45.5ch, estimated) holds its place.
- Coverage banner (`components/tests/cost/banner`): what share of the
  organization's CI runner-hours the page covers over B's days, as one strip
  (other repositories; this repository's builds, lint and other jobs; test
  jobs outside the workflow scope; then the page's own: no reports, setup and
  idle, active test time), with an ⓘ holding the definitions.
- Usage by owner (`components/tests/cost/owners`): B's runner-hours (or $)
  by owner as horizontal bars, largest first, each split by machine, "N more
  owners" and the Unattributed row (its two buckets on a click) beneath,
  with the machine key beside them; striped hours have a machine estimated
  from their runner label. They have no dates of their own: they read B
  (`GET /api/tests/cost/owners`), and their keys set A and B for the whole
  page: Last day and Last 7 days put Trends' dod and 7v7 presets in force
  (the rollup kept when their days sit on its bars), Last 3 days writes `a`
  and `b` as a pick in Trends does, so its link pins the dates. A click on
  an owner or a machine is the drill's pill. A machine's ▸ lists its runner
  labels, and a row's › opens a drawer of its machines and runners; in $
  each has its $/h over B (marked ~ on an average: every machine's, and a
  runner's whose rate changed over B) and its unpriced hours, and the
  runners without a rate are named. $
  prices each day at that day's rate, as the drill does. The panel folds,
  and the fold is kept in the browser (localStorage), not the URL; folded,
  it asks for nothing.
- Trends (`components/tests/cost/trends`): daily, weekly or monthly bars
  stacked by owner or by machine, in hours or $, per bar (Total; a partial
  bar counts as a whole one), per commit (push:main runner-hours over the
  pushes to main) or per active PR (`per=pr`): the runner-hours of
  PR-triggered jobs (`pull_request` and `pull_request_review` events and
  `ciflow/` pushes, triggers `pull_request` and `ciflow` in `ci.test_cost`) over active
  PR-days, each UTC day's active PRs summed over the days counted, so a week
  or A and B read Σ PR hours ÷ Σ daily active PRs and a rollup switch never
  changes a side. A day's active PRs are the repository's distinct pull
  requests with such a run, or a re-run's attempt, started that day, whatever
  the workflow scope, owner, machine or file: `default.workflow_run`
  deduplicated per attempt (each `(id, run_attempt)`'s latest row; skipped
  and action_required attempts left out), each run's PR from
  its `ciflow/` tag's number, else its one pull request of the same
  repository, else a head SHA only one of the repository's pull requests
  has, else its head repository and branch. A day whose latest computation
  has no PR-trigger split (`pr_unclassified`: its PR hours still sit in
  other) is left out of both sums: a bar of such days alone draws none and
  its tooltip says "no PR data", A or B with only such days reads "no PR
  data", never 0, a side or the drawn window with some says how many days
  have the split, and in $ only the priced days with the split count. An
  answer without `pr_unclassified` reads as having no day with the split.
  Two periods, A (compared against) and B (studied), are
  picked on the chart (`lib/tests/cost/select.ts`): arm A or B, click a bar,
  drag to draw, drag an edge to stretch, arrow keys to move, Swap; Show sets
  how many bars. The Quick row's relative presets (day over day, week over
  week, month over month, last 7 vs prior 7, last 28 vs prior 28) keep a
  bookmark current. No bar's slot is thinner than 10 px
  (`lib/tests/cost/trendLayout.ts`): a window that fits fills the plot as
  before, and a longer one (only Day windows: past 113 days on a 1,200 px
  chart) scrolls sideways under the fixed y-axis, the bars, the rate strip and
  the axis on one x, opening at the newest bars with B in view. The bars' own
  scrollbar is hidden and, only then, a thin one under the axis stands for
  it, as the run grid's footer scrollbar does on the tests page (the same
  thin bar in the theme's disabled-action grey, the two scrollers kept in
  step both ways), with A and B as small grey and blue marks along its track
  where they lie in the whole window. A band scrolled wholly out of view
  trades its tab for a "◂ A · range" or "B · range ▸" pill at that edge
  (in date order when both are there), which scrolls the band back into view
  by the nearest edge and leaves the keys on the chart; tabs keep clear of
  the pills. A band before the drawn bars keeps its own pill, dashed and
  titled "… is off the chart · widens Show", which widens Show (disabled
  when the band is before the data). A drag held within 32 px of the view's
  edge, once it moves toward it, scrolls on and keeps drawing; a click or the
  keys bring the band they moved into view; Home and End scroll to the
  window's ends; the trackpad and Shift+wheel scroll, the vertical wheel
  still scrolls the page. The y-scale is the whole window's, and the view is
  the chart's own: it never reaches the URL, A and B, or a request, and the
  reducer still reaches every bar drawn. For debugging the layout, the URL's
  `minslot` (px, 0–1,000, not offered on the page) replaces the 10 px:
  `minslot=64` makes a short window scroll, such as Day 14 or the first weeks
  of data on a wide screen, and `minslot=0` lets the bars thin without limit,
  as before the minimum. It changes the drawing only.
- Drill (`components/tests/cost/drill`), inside Trends: a trail of owner,
  machine and test file pills (By owner or By machine picks what the root
  lists), a head of A and B figures, and a table of A against B row by row
  with the change and %, rows opening in place, down to a test file's
  configurations and test cases (`GET /api/tests/cost/cases`, a heavy query
  behind a cheap gate, asked only on request). The bars follow the trail.
  Per active PR, the root's head adds its active PRs a day and a row with
  no PR-triggered hours on either side reads "not on PRs".
- Rate strip (`RateStrip`): in $ with a rates file, a thin row under the
  bars, a segment per rate period with its $/h (provisional ones dashed),
  days no period lists hatched "no rates".
- Workflows card (`WorkflowsCard`), folded at the end: each workflow's share
  of the window's runner-hours, the four largest listed with ticked ones
  pinned, "+ N more" and a search; ticking makes a custom scope.
- Every choice lives in the URL under `COST_PAGE_PARAMETER_DEFINITIONS`
  (`lib/api/tests/cost/page.ts`), defaults left off, read by
  `lib/tests/cost/query.ts` and written by one writer
  (`lib/tests/cost/urlState.ts`): a new workflow scope or attribution
  pushes a history entry, anything else replaces. An older link's `owner` and `machine` become
  the trail; `split_by`, `cells` and `only` leave the URL with the next
  write. Every color comes from the theme's mode (`lib/tests/cost/colors.ts`).

## Verifying a change

- `yarn test test/tests` runs the unit tests for the glue and the cells, and
  for the test page's title, hook and request helpers
  (`test/tests/testPage.test.tsx`).
- `npx tsc --noEmit` and `npx eslint` on the touched files; `yarn format`.
- `yarn dev` with the ClickHouse credentials local development uses, then open
  `/tests/pytorch/pytorch` and check both themes, each header in both
  directions, no header label moving when hovered or sorted, the duration
  header on two lines whether or not it is sorted or hovered, each of the
  row's three choices (by the pointer and from the keyboard: Enter or Space
  opening the menu with the focus on an item, the arrows moving it, Escape
  closing it with the focus back on the control; the last code source
  greyed; the menu staying under the control's right edge while a choice
  changes the control's width), each header key's menu (the Environment menu's eleven rows in
  view at once, a row unfolded and folded again, a low row scrolled up, the
  key filled in the accent once something is chosen, the label still
  sorting), a token clicked in an Environment cell and in a Config cell (the
  key and the URL follow), text typed in the Name header's search (the
  skeleton at once, the URL after the pause, the earlier request aborted when
  typing goes on, focus kept), a file and a suite clicked in a Name cell, the
  clear button and Escape, the environment tooltip, the case name, the
  Health block or healthy word and the duration figure as links (the name
  bare, the two figures carrying `window=`, `ran_on=`, `environment=` and
  `env_vars=`; underlined at full strength on hover where the tokens are
  grey; a drag across each selecting its text without leaving the page;
  Cmd-click opening a tab), the softened repeats when sorted by
  Environment, next and
  previous, a page size change, each cell of the band (the header keys, the
  sort arrow and the URL follow, the row keeps its window and languages;
  the cell is marked whole, its button reading Showing until the pointer
  leaves and Clear when it returns; Unhealthy is marked on a bare URL, reads
  Showing under the pointer too and ignores a click; the mark goes with any
  filter, search, sort or code source added, `?status=failing` included, and
  with any window but the default (`?window=12h` and `?window=7d` mark no
  cell), and stays through a language change; another view's mark stays
  through a window or language change, except Blocking viable/strict's
  outside 12 hours, which choosing it from a bare URL sets in the row;
  clearing it, or choosing Unhealthy after it, takes the row back to 3
  hours with Unhealthy marked, and choosing Unhealthy from any window does
  the same; Unhealthy's figure staying the 3-hour count while the row is in
  another window; a click on another marked cell returning to the list's
  defaults in the same window and languages, where Unhealthy is marked
  again if that window is the default; each figure against the table it
  leads to, a count being the rows over all the table's pages, Unhealthy's
  the failing and flaky rows the default table begins with, under two dots;
  Tab reaching each cell,
  Enter choosing it; the band three and two cells across in a narrow window;
  at 1920px no caption cut off but the slowest test's name, and each button
  with its word, which goes below about 1720px), the row (Cost leading to
  the cost page and Tests back, the page's own tab clearing every parameter;
  the choices dropping under the tabs, the hairline staying under the tabs,
  in a window narrower than about 840px; on the cost page, the Workflows
  select (a preset, All, and a set ticked in the workflows card shown and
  kept), the rates control (Tab reaching each part with its ring, the
  download in a new tab, the picker from Add rates… and from the loaded
  file's name, ✕ clearing, the Format popover and the focus back on Format
  after it, the frame lit and "Drop rates files to load" while a file is
  dragged over the page, the alert for a bad file), and the facts band lined up with the tests page's band in both
  themes, held in place while the answers load), an
  empty repository (`/tests/pytorch/no-such-repo`), an invalid sort (`?sort=bogus`) and a
  choice the options do not offer (`?window=5d` or `?device_name=none`, which
  show the default), and a URL carrying exact name filters
  (`?file=test/test_torch.py&case_name=test_add`: chips in the Name header,
  the table narrowed to them, each chip's button taking its value out, and
  the `hud_url` of `/api/tests?repo=pytorch/pytorch&file=test/test_torch.py`
  opening the same table). `/api/tests/options` itself is a plain JSON page
  to look at. The grid only mounts on the client, so the server-rendered HTML shows
  the row and the band's placeholders alone; judge the table in a browser.
- For the test page, open `/tests/pytorch/pytorch/test/<id>` with an id from
  the list (`/api/tests?repo=pytorch/pytorch&limit=1`) and check the header
  in both themes, each crumb's link (the list, then searched by file, then by
  file and suite), a long case name wrapping at its joints, the three pills
  and the first-seen tooltip, a
  module-level function (no suite crumb), an unknown id (`/test/1`, the
  warning), a malformed id (`/test/abc`, the API's error with Retry), a test
  of another repository (its id under `/tests/pytorch/vision/`, the warning)
  and, with `HUD_API_REQUIRE_AUTH=1`, that it all loads signed out.
  Then the grid, in both themes: the five header keys and their URL
  parameters (the commit search with a hash in and out of the window and
  its messages, `commit=`; code source and window, `ran_on=`, `window=`;
  the outcomes shown, `outcomes=`, and its empty sentence; the time bar
  checkbox, `time_bar=0`, unticked and disabled on pull requests); the plot
  scrolling under the fixed columns on pull requests, the footer's
  scrollbar and day labels in step with it and a found commit scrolled
  into view; a split run's two capsules; the hover card over
  a cell, over a stretch of the time bar and over an empty column, and that
  it stays clear of the header stuck to the viewport's top on a grid taller
  than the window; a click opening the decisive job; the `+N vars` badge
  opening its panel by click, Enter and Space; the pinned commit's band and
  footer pill; the code sources key with both chosen
  (`ran_on=main,pull_request`, the key reading "main and pull requests"); a
  Health block clicked on the list landing on its configuration's lanes
  banded in blue and scrolled into view, the strip unpinning by click,
  Enter and Space, and a pin naming no lane (`?environment=1&env_vars=1`)
  said above the rows with its Unpin; the sticky header and footer while
  scrolling; and the Retry of a failed options load asking the options
  again.
- For the commit page's GreenLight pill, open
  `/tests/pytorch/pytorch/commit/<sha>` for a head GreenLight reviewed (the
  heads of a recent pull request with a Green Light section in its Dr.CI
  comment; `/api/tests/commit/<sha>/greenlight?repo=pytorch/pytorch` is a
  plain JSON page to look at) and check, in both themes: the pill first in
  the facts, in the verdict's tone; a review in flight in grey, its lamp
  alone pulsing between yellow and green, and the lamp a still yellow dot
  with the browser's reduced-motion emulation on; "No verdict" on a commit
  GreenLight did not review, most of main; "Unavailable" and its Retry with
  the request
  blocked in the browser's network tools; no pill under another repository
  (`/tests/pytorch/vision/commit/<sha>`); the placeholder holding the pill's
  place on a slow connection; the tray opening by click, Enter and Space and
  folding by each of them, by Escape, with focus back on the pill, and by a
  click elsewhere, but not by a click inside it; the summary and the table
  not moving; the tray within the row of pills in a narrow window; a merged
  commit's tray naming the pull request head and linking its page; and,
  signed in with write access, "Report wrong verdict" opening its dialog
  over the tray (do not file one to test). The sign-in completes only on
  the host `NEXTAUTH_URL` names, so a dev server opened by another name
  shows no report button. Jest has no DOM, so the unfolding itself is only
  seen here; slow it with the browser's animation tools.
- For the commit header's pull request and commit pill, open a pull request
  head, a commit on main and a merge bot's revert (a `Revert "..."` on main,
  which has no pull request of its own) and check, in both themes: one grey
  pill, the SHA a chip inside its end; the pointer on "PR #N" darkening the
  pill and on the chip ringing the chip alone; Tab reaching the pull request,
  the pill ringed, and then the commit, the chip ringed; a press just above
  or below the chip, still within the pill, opening the commit; and the
  revert's pill saying "Commit" and opening the commit wherever it is
  pressed.
- For the pull request page, open `/tests/pytorch/pytorch/pull/<number>` for
  an open pull request of pytorch/pytorch and check that the URL becomes the
  page of the head `gh pr view <number> --json headRefOid` names, that back
  skips the pull request page, that `?status=passed` is passed on, and that
  an unknown number (`/pull/999999999`, the warning) and a malformed one
  (`/pull/abc`, the API's error with Retry) say so.
