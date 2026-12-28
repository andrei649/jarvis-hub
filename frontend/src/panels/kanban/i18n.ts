/**
 * Plugin-scoped i18n for kanban — bundles shipped under the plugin id via
 * ctx.i18n.register (#67303), never touching core en.ts. usePluginI18n('kanban')
 * returns a stringly-typed t(key, …); `useKanban()` binds it to the message
 * SHAPE so components keep typed `k.newTask` / `k.moveTo(label)` access.
 */

import { useMemo } from 'react'
import { defineCatalog } from '../../frame/strings'
import { useAppearanceContext } from '../../theme/appearance-context'
type PluginTranslate = (key: string, ...args: unknown[]) => string

type KanbanMessages = {
  nav: string
  openBoard: string
  /** Command label — shows in the ⌘K palette AND as the keybind panel row,
   *  so it carries the "Kanban: " prefix the palette convention wants. */
  newTaskCommand: string
  countTip: (running: number, ready: number) => string
  col: Record<
    'archived' | 'blocked' | 'done' | 'ready' | 'review' | 'running' | 'scheduled' | 'todo' | 'triage',
    { label: string; help: string }
  >
  locked: { review: string; running: string; scheduled: string }
  arcRunning: string
  arcStale: string
  title: string
  orchestrationSettings: string
  newTask: string
  filterCards: string
  noMatch: string
  noTasks: string
  open: string
  select: (modifier: string) => string
  deselect: string
  moveTo: (label: string) => string
  delete: string
  reviewChecking: string
  attachedTip: (name: string) => string
  orchestratorTip: (name: string) => string
  autoAssignTip: (name: string) => string
  wontRun: string
  wontRunTip: string
  noHeartbeat: string
  expand: (label: string) => string
  collapse: (label: string) => string
  newTaskIn: (label: string) => string
  empty: string
  unassigned: string
  filters: string
  allProfiles: string
  allTenants: string
  showArchived: string
  groupRunning: string
  nSelected: (n: number) => string
  moveToShort: string
  assign: string
  unassignAction: string
  archive: string
  clearSelection: string
  refused: string
  bulkFailed: (failed: number, total: number, err: string) => string
  titlePlaceholderTriage: string
  titlePlaceholder: string
  descPlaceholder: string
  priority: string
  workspace: string
  boardDefaultSuffix: string
  workspaceOverride: string
  model: string
  modelInherit: string
  modelClear: string
  modelHint: string
  workspaceInherit: string
  workspaceInheritDir: (dir: string) => string
  workspaceInheritGeneric: string
  assignee: string
  defaultOption: (name: string) => string
  parkedOption: string
  skills: string
  skillsPlaceholder: string
  parent: string
  noParent: string
  goalMode: string
  creating: string
  createTask: string
  cancel: string
  save: string
  estimate: string
  estimateEffort: string
  estimating: string
  reEstimate: string
  makesModelCall: string
  estimateTip: string
  estimateTipLong: string
  roughEstimate: string
  tokUnit: string
  couldNotEstimate: string
  complexity: Record<'L' | 'M' | 'S', string>
  introBody: string
  introGotIt: string
  // drawer — activity prose
  evtCreated: (where: string, assignee: string) => string
  evtMovedTo: (col: string) => string
  evtParentReopened: (parent: string) => string
  evtAssignedTo: (assignee: string) => string
  evtUnassigned: string
  evtCommentBy: (author: string) => string
  evtClaimedReview: string
  evtClaimedWorker: string
  evtWorkerStarted: string
  evtCompleted: string
  evtBlocked: string
  evtUnblocked: (col: string) => string
  evtReclaimed: string
  evtSpecified: string
  evtPromoted: string
  evtScheduled: string
  evtArchived: string
  evtReprioritized: (priority: string) => string
  someone: string
  // drawer — meta + sections
  metaPriority: string
  metaTenant: string
  metaCreatedBy: string
  metaCreated: string
  metaWorkerPid: string
  readyUnassignedTitle: string
  readyUnassignedBody: string
  diagnosticsN: (n: number) => string
  commandCopied: string
  description: string
  editDescription: string
  cancelEdit: string
  noDescription: string
  result: string
  latestSummary: string
  noRecordedResult: string
  dependencies: string
  blockedBy: string
  blocks: string
  comments: (n: number) => string
  commentsHelpRunning: string
  commentsHelp: string
  send: string
  comment: string
  messageWorker: string
  addComment: string
  deliveredLive: string
  requeueWithNote: string
  notePosted: string
  activity: (n: number) => string
  runs: (n: number) => string
  workerLog: string
  workerLogTail: string
  attachments: (n: number) => string
  noAttachments: string
  uploadAttachment: string
  taskActions: string
  copyTaskId: string
  copyTitle: string
  copiedId: (id: string) => string
  copiedTitle: string
  close: string
  working: string
  // board switcher
  board: string
  newBoard: string
  /** Tooltip on the page-header trigger — names the ACTION, since the visible
   *  text is the board's own name and reads as a static label otherwise. */
  switchBoard: string
  newBoardDots: string
  // Menu labels are bare verbs — the board they act on is the one named in the
  // switcher's trigger. The nouns come back for the native file-dialog and
  // in-app dialog titles, which stand alone.
  exportDots: string
  importDots: string
  renameDots: string
  settingsDots: string
  exportBoardTitle: string
  importBoardTitle: string
  boardExported: (path: string) => string
  boardImported: (name: string) => string
  boardImportedAs: (slug: string) => string
  renameBoardTitle: string
  deleteBoardTitle: (name: string) => string
  deleteBoardConfirm: string
  boardArchived: (path: string) => string
  boardSettingsFor: (name: string) => string
  name: string
  boardNamePlaceholder: string
  slug: (slug: string) => string
  project: string
  noProject: string
  projectHintPre: string
  projectHintCmd: string
  createBoard: string
  // orchestration
  orchestratorProfile: string
  defaultAssignee: string
  defaultParen: string
  autoDecompose: string
  profileDescriptions: string
  profileDescriptionsHint: string
  profileGoodAt: string
  auto: string
  // native/toast notifications for terminal worker events (completion-notify)
  notify: {
    completedTitle: string
    blockedTitle: string
    blockLoopTitle: string
    gaveUpTitle: string
    /** Body for gave_up — the raw worker error rides in the toast `detail`. */
    gaveUpBody: string
    crashedTitle: string
    timedOutTitle: string
    openKanban: string
    artifacts: (n: number) => string
  }
  ui: {
    lockedLaneError: string
    confirmDeleteTask: string
    confirmDeleteSelected: (n: number) => string
    statsAndDiagnostics: string
    statsAndDiagnosticsRegion: string
    dismissError: string
    activeWorkers: string
    loadingActiveWorkers: string
    activeWorkersUnavailable: string
    noActiveWorkers: string
    boardStats: string
    oldestReadyWait: (val: string) => string
    none: string
    noStatsLoaded: string
    diagnosticsCount: (n: number) => string
    diagnosticSeverity: string
    allSeverities: string
    severityWarningPlus: string
    severityErrorPlus: string
    severityCritical: string
    noActiveDiagnostics: string
    dispatchBusy: string
    dispatchNoItems: string
    boardSettings: string
    archiveBoard: string
    exportBoard: string
    importBoard: string
    saveBoard: string
    saveName: string
    exportArchive: string
    importArchive: string
    moreBoardActions: string
    setActiveBoard: string
    activeServerBoardSet: (slug: string) => string
    archiveConfirm: (name: string) => string
    exportOutputPath: string
    exportOutputPlaceholder: string
    includeAttachments: string
    includeWorkerLogs: string
    archivePath: string
    slugOverride: string
    slugOverridePlaceholder: string
    switchAfterImport: string
    defaultWorkdir: string
    inheritProjectPath: string
    noProjectShort: string
    boardSettingsNote: string
    tasksCount: (n: number) => string
    searchTasks: string
    orchestration: string
    requestDispatch: string
    loadingBoard: string
    kanbanBoardRegion: string
    selectedTasksToolbar: string
    moveSelected: string
    assignSelected: string
    deleteSelected: string
    boardWorkspace: (dir: string) => string
    defaultAssigneeFooter: (who: string) => string
    autoDecomposeShort: string
    registeredProfiles: string
    registeredProfilesReadonly: string
    unavailable: string
    titleLabel: string
    workspaceOverrideShort: string
    unassignedCap: string
    parkUnassigned: string
    skillsShort: string
    parentShort: string
    modelOverrides: string
    modelOverrideLabel: string
    providerOverrideLabel: string
    optionalProvider: string
    reasoningEffort: string
    inheritCap: string
    goalTurns: string
    goalSection: string
    goalAgreed: string
    goalRefused: string
    goalUnjudged: string
    goalNoVerdict: string
    goalWhatWasDone: string
    goalHandIn: string
    goalAccept: string
    updateWaiting: string
    updateUnknown: string
    updateHeld: string
    updateFailed: string
    diagUnavailable: string
    diagChooseAgent: string
    diagCopyFailed: (command: string) => string
    updatesOff: string
    taskDetails: string
    closeTask: string
    loadingTask: string
    readyUnassignedBanner: string
    decisionNeededBanner: string
    saveDescription: string
    noDescriptionShort: string
    discussInChat: string
    childResults: string
    activitySection: string
    workerHistoryTab: string
    activityTab: string
    commentsTab: string
    postComment: string
    replyAndResume: string
    whyTaskWaits: string
    refreshTask: string
    reviewCurrentWait: string
    noRunsRecorded: string
    statusLabel: string
    assignProfile: string
    taskPriority: string
    copyPath: string
    inheritProfile: string
    loadModelOptions: string
    addLink: string
    notifications: string
    channelLabel: string
    subscribeChannel: string
    unsubscribeChannel: string
    taskMetadata: string
    workerControls: string
    reasonOptional: string
    recoverInterruptedRun: string
    stopAndReassign: string
    wakeDate: string
    parkUntil: string
    changeDate: string
    wakeNow: string
    wakesOn: (when: string) => string
    parkedUntilYou: string
    wakeDateNote: string
    pauseDispatch: string
    resumeDispatch: string
    boardUnreadable: string
    boardPaused: string
    reassign: string
    reviewSection: string
    reviewHandedIn: (who: string, reviewer: string) => string
    reviewWhatWasDone: string
    reviewSend: string
    reviewReviewer: string
    reviewNobody: string
    reviewWhatChanges: string
    reviewRequestChanges: string
    reviewReopen: string
    reviewAccept: string
    reviewNote: string
    reviewStop: string
    reviewStopWhy: string
    reviewForced: (run: number) => string
    reviewSentBack: (who: string) => string
    reviewAccepted: string
    reviewWaiting: string
    reviewFolderKept: (path: string) => string
    reviewReviewerAtWork: string
    boardOff: string
    dispatchOff: string
    orchestrationNote: string
    autoDecomposeNote: (perPass: number) => string
    planningUsed: (used: number | null, daily: number) => string
    readFirst: string
    readFirstNote: string
    splitInto: (n: number, held: boolean) => string
    writtenOut: (held: boolean) => string
    swarm: string
    newSwarm: string
    swarmNote: string
    swarmGoal: string
    swarmWorker: (n: number) => string
    swarmWorkerTitle: (n: number) => string
    swarmAddWorker: string
    swarmRemoveWorker: (n: number) => string
    swarmVerifier: string
    swarmSynthesizer: string
    swarmCreate: string
    swarmState: Record<string, string>
    swarmStep: Record<string, string>
    swarmBlackboard: string
    nobody: string
    specify: string
    decompose: string
    taskLog: string
    noDurableLog: string
    attachmentsHeading: string
    actionsHeading: string
  }
}

export const en: KanbanMessages = {
  nav: 'Kanban',
  openBoard: 'Kanban: Open board',
  newTaskCommand: 'Kanban: New task',
  countTip: (running, ready) => `Kanban — ${running} running, ${ready} ready`,
  col: {
    triage: { label: 'Triage', help: 'Raw ideas — a specifier fleshes out the spec.' },
    todo: { label: 'Todo', help: 'Waiting on dependencies, or unassigned.' },
    scheduled: { label: 'Scheduled', help: 'Waiting for a scheduled time to arrive.' },
    ready: { label: 'Ready', help: 'Dependencies satisfied — assign a profile and the dispatcher runs it.' },
    running: { label: 'Running', help: 'Claimed by a worker — an agent is on it. Set by the dispatcher.' },
    blocked: { label: 'Blocked', help: 'The worker asked for human input.' },
    review: { label: 'Review', help: 'A review agent is checking the work. Set by the dispatcher.' },
    done: { label: 'Done', help: 'Completed; dependent children become ready.' },
    archived: { label: 'Archived', help: 'Hidden from the default board view.' }
  },
  locked: {
    review: 'Review is entered by the dispatcher when a review agent takes the card.',
    running: 'Running is set by the dispatcher when a worker claims the card.',
    scheduled: 'Scheduled needs a date: open the card and park it there. It can’t be dragged into.'
  },
  arcRunning: 'An agent is working on this now.',
  arcStale: 'Claimed, but no worker heartbeat for 2+ minutes — the dispatcher will reclaim it.',
  title: 'Kanban',
  orchestrationSettings: 'Orchestration settings',
  newTask: 'New task',
  filterCards: 'Filter cards…',
  noMatch: 'No tasks match the filters',
  noTasks: 'No tasks on this board',
  open: 'Open',
  select: modifier => `Select (${modifier}-click)`,
  deselect: 'Deselect',
  moveTo: label => `Move to ${label}`,
  delete: 'Delete',
  reviewChecking: 'A review agent is checking the completed work.',
  attachedTip: name => `${name} is attached — the dispatcher hands this over on its next tick (≤1m).`,
  orchestratorTip: name => `${name} (the orchestrator) picks this up on the next tick and writes the spec.`,
  autoAssignTip: name => `Auto-assigns to “${name}” (kanban.default_assignee) on the next dispatch tick.`,
  wontRun: "won't run",
  wontRunTip:
    'Ready cards only run once a profile is assigned. Open the card and set an assignee, or configure a default assignee in orchestration settings.',
  noHeartbeat: 'no heartbeat',
  expand: label => `Expand ${label}`,
  collapse: label => `Collapse ${label}`,
  newTaskIn: label => `New task in ${label}`,
  empty: 'Empty',
  unassigned: 'unassigned',
  filters: 'Filters',
  allProfiles: 'All profiles',
  allTenants: 'All tenants',
  showArchived: 'Show archived',
  groupRunning: 'Group Running by profile',
  nSelected: n => `${n} selected`,
  moveToShort: 'Move to',
  assign: 'Assign',
  unassignAction: 'Unassign',
  archive: 'Archive',
  clearSelection: 'Clear selection (Esc)',
  refused: 'refused',
  bulkFailed: (failed, total, err) => `${failed} of ${total} failed — ${err}. Failed cards stay selected.`,
  titlePlaceholderTriage: 'Rough idea — a specifier will flesh it out',
  titlePlaceholder: 'Title',
  descPlaceholder: 'Description (optional)',
  priority: 'Priority',
  workspace: 'Workspace',
  boardDefaultSuffix: ' · board default',
  workspaceOverride: 'Workspace path (optional override)',
  model: 'Model',
  modelInherit: 'Profile default',
  modelClear: 'Clear model override',
  modelHint: 'Runs this task on a specific model and thinking depth. Unset uses the assigned profile’s own.',
  workspaceInherit: 'Inherits the board’s project directory',
  workspaceInheritDir: dir => `Leave empty to inherit ${dir}`,
  workspaceInheritGeneric: 'Leave empty to inherit the board’s project directory.',
  assignee: 'Assignee',
  defaultOption: name => `${name} (default)`,
  parkedOption: "unassigned (parked — won't run)",
  skills: 'Skills (comma-separated)',
  skillsPlaceholder: 'translation, github',
  parent: "Parent (blocks until it's done)",
  noParent: '— no parent —',
  goalMode: "Goal mode (worker loops until a judge agrees it's done)",
  creating: 'Creating…',
  createTask: 'Create task',
  cancel: 'Cancel',
  save: 'Save',
  estimate: 'Estimate',
  estimateEffort: 'Estimate effort',
  estimating: 'Estimating…',
  reEstimate: 'Re-estimate',
  makesModelCall: 'makes a model call',
  estimateTip: 'Rough token + complexity estimate from the auxiliary model — makes a model call.',
  estimateTipLong: 'Runs a quick auxiliary-model call to estimate tokens + complexity. A rough guide, not a bill.',
  roughEstimate: 'Rough estimate',
  tokUnit: 'tok',
  couldNotEstimate: 'Could not estimate',
  complexity: { S: 'Small', M: 'Medium', L: 'Large' },
  introBody:
    'You don’t run the cards — agents do. Put a card in Ready with an assignee and an agent picks it up within a minute. No assignee, no run. Triage: an agent rewrites the idea into a proper task first. Todo: waiting on other cards. Scheduled: waiting on a timer. Running and Review: the agents’ lanes, hands off. Blocked: it’s waiting on you. Results come back on the card.',
  introGotIt: 'Got it',
  evtCreated: (where, assignee) =>
    `created${where ? ` in ${where}` : ''}${assignee ? ` · assigned to ${assignee}` : ''}`,
  evtMovedTo: col => `moved to ${col}`,
  evtParentReopened: parent => `parent ${parent} reopened`,
  evtAssignedTo: assignee => `assigned to ${assignee}`,
  evtUnassigned: 'unassigned',
  evtCommentBy: author => `comment by ${author}`,
  evtClaimedReview: 'claimed by a review agent',
  evtClaimedWorker: 'claimed by a worker',
  evtWorkerStarted: 'worker started',
  evtCompleted: 'completed',
  evtBlocked: 'blocked — needs human input',
  evtUnblocked: col => `unblocked${col ? ` → ${col}` : ' → Ready'}`,
  evtReclaimed: 'reclaimed — returned to the queue',
  evtSpecified: 'spec written by the triage agent',
  evtPromoted: 'dependencies done — promoted to Ready',
  evtScheduled: 'scheduled for later',
  evtArchived: 'archived',
  evtReprioritized: priority => `priority set to ${priority}`,
  someone: 'someone',
  metaPriority: 'Priority',
  metaTenant: 'Tenant',
  metaCreatedBy: 'Created by',
  metaCreated: 'Created',
  metaWorkerPid: 'Worker pid',
  readyUnassignedTitle: 'Ready, but unassigned — this card will never run.',
  readyUnassignedBody:
    'The dispatcher only claims Ready cards that have an assignee. Pick a profile in the Assignee field above (or set a default assignee in the orchestration settings) and it runs within a minute.',
  diagnosticsN: n => `Diagnostics · ${n}`,
  commandCopied: 'Command copied',
  description: 'Description',
  editDescription: 'Edit description',
  cancelEdit: 'Cancel edit',
  noDescription: 'No description yet.',
  result: 'Result',
  latestSummary: 'Latest summary',
  noRecordedResult: 'No result recorded',
  dependencies: 'Dependencies',
  blockedBy: 'Blocked by',
  blocks: 'Blocks',
  comments: n => `Comments · ${n}`,
  commentsHelpRunning:
    'This task is running. Your note is folded into the worker’s current turn within a few seconds — no block/unblock dance. “Requeue with note” instead restarts the task from scratch with your note in context.',
  commentsHelp:
    'Comments are added to the task thread. When a worker picks the task up it reads them as part of its context.',
  send: 'Send',
  comment: 'Comment',
  messageWorker: 'Message the running worker…',
  addComment: 'Add a comment…',
  deliveredLive: 'Delivered to the running worker within a few seconds.',
  requeueWithNote: 'Requeue with note',
  notePosted: 'Note posted — worker requeued',
  activity: n => `Activity · ${n}`,
  runs: n => `Runs · ${n}`,
  workerLog: 'Worker log',
  workerLogTail: 'Worker log · tail',
  attachments: n => `Attachments · ${n}`,
  noAttachments: 'No attachments yet.',
  uploadAttachment: 'Upload attachment',
  taskActions: 'Task actions',
  copyTaskId: 'Copy task id',
  copyTitle: 'Copy title',
  copiedId: id => `Copied ${id}`,
  copiedTitle: 'Copied title',
  close: 'Close',
  working: 'working',
  board: 'Board',
  newBoard: 'New board',
  switchBoard: 'Switch board',
  newBoardDots: 'New board…',
  exportDots: 'Export…',
  importDots: 'Import…',
  renameDots: 'Rename…',
  settingsDots: 'Settings…',
  exportBoardTitle: 'Export board…',
  importBoardTitle: 'Import board…',
  boardExported: path => `Board exported to ${path}`,
  boardImported: name => `Imported ${name}`,
  boardImportedAs: slug => `That name was taken — imported as ${slug}`,
  renameBoardTitle: 'Rename board',
  deleteBoardTitle: name => `Delete "${name}"?`,
  deleteBoardConfirm: 'The board is archived, not erased — its tasks and attachments stay on disk and can be restored.',
  boardArchived: path => `Board archived to ${path}`,
  boardSettingsFor: name => `Board settings — ${name}`,
  name: 'Name',
  boardNamePlaceholder: 'Board name',
  slug: slug => `slug: ${slug}`,
  project: 'Project',
  noProject: 'No project (scratch sandboxes)',
  projectHintPre:
    'New tasks run in the project’s repo (a worktree per task); each task can still override its workspace at creation. Manage projects with ',
  projectHintCmd: 'nerva project',
  createBoard: 'Create board',
  orchestratorProfile: 'Orchestrator profile',
  defaultAssignee: 'Default assignee',
  defaultParen: '(default)',
  autoDecompose: 'Auto-decompose triage tasks',
  profileDescriptions: 'Profile descriptions',
  profileDescriptionsHint:
    'Descriptions guide the decomposer’s routing. Auto-generate with the auxiliary model, or write your own.',
  profileGoodAt: 'What is this profile good at?',
  auto: 'Auto',
  notify: {
    completedTitle: 'Task completed',
    blockedTitle: 'Task blocked — needs your input',
    blockLoopTitle: 'Task routed to triage — needs a decision',
    gaveUpTitle: 'Task stopped',
    gaveUpBody: 'Nerva couldn’t finish this task. Open Kanban to see why and reassign it.',
    crashedTitle: 'Task hit a problem — Nerva will retry it automatically',
    timedOutTitle: 'Task took too long — Nerva will retry it automatically',
    openKanban: 'Open Kanban',
    artifacts: (n: number) => `${n} artifacts`
  },
  ui: {
    lockedLaneError: 'That lane is managed by the worker workflow.',
    confirmDeleteTask: 'Delete this task?',
    confirmDeleteSelected: n => `Delete ${n} selected tasks?`,
    statsAndDiagnostics: 'Stats & diagnostics',
    statsAndDiagnosticsRegion: 'Stats and diagnostics',
    dismissError: 'Dismiss error',
    activeWorkers: 'Active workers',
    loadingActiveWorkers: 'Loading active workers…',
    activeWorkersUnavailable: 'Active workers unavailable.',
    noActiveWorkers: 'No active running workers',
    boardStats: 'Board stats',
    oldestReadyWait: val => `Oldest ready wait: ${val}`,
    none: 'none',
    noStatsLoaded: 'No stats loaded',
    diagnosticsCount: n => `Diagnostics (${n})`,
    diagnosticSeverity: 'Diagnostic severity',
    allSeverities: 'All severities',
    severityWarningPlus: 'Warning+',
    severityErrorPlus: 'Error+',
    severityCritical: 'Critical',
    noActiveDiagnostics: 'No active diagnostics',
    dispatchBusy: 'Dispatch is busy; no new request was queued.',
    dispatchNoItems: 'No queue items returned.',
    boardSettings: 'Board settings',
    archiveBoard: 'Archive board',
    exportBoard: 'Export board',
    importBoard: 'Import board',
    saveBoard: 'Save board',
    saveName: 'Save name',
    exportArchive: 'Export archive',
    importArchive: 'Import archive',
    moreBoardActions: 'More board actions',
    setActiveBoard: 'Set active board',
    activeServerBoardSet: slug => `Active server board set to ${slug}.`,
    archiveConfirm: name => `Archive ${name}? This board can be recovered from archived board data.`,
    exportOutputPath: 'Export output path',
    exportOutputPlaceholder: 'Default scoped archive path',
    includeAttachments: 'Include attachments',
    includeWorkerLogs: 'Include worker logs',
    archivePath: 'Archive path',
    slugOverride: 'Slug override',
    slugOverridePlaceholder: 'Optional board slug',
    switchAfterImport: 'Switch after import',
    defaultWorkdir: 'Default workdir',
    inheritProjectPath: 'Inherit project primary path',
    noProjectShort: 'No project',
    boardSettingsNote: 'The project and workdir become this board’s default workspace only after the server accepts the update.',
    tasksCount: n => `${n} tasks`,
    searchTasks: 'Search tasks',
    orchestration: 'Orchestration',
    requestDispatch: 'Request dispatch',
    loadingBoard: 'Loading Kanban board…',
    kanbanBoardRegion: 'Kanban board',
    selectedTasksToolbar: 'Selected tasks',
    moveSelected: 'Move selected',
    assignSelected: 'Assign selected',
    deleteSelected: 'Delete selected',
    boardWorkspace: dir => `Board workspace: ${dir}`,
    defaultAssigneeFooter: who => `Default assignee: ${who}`,
    autoDecomposeShort: 'Auto decompose',
    registeredProfiles: 'Registered profiles',
    registeredProfilesReadonly: 'Registered profiles are read-only here. You can assign them to tasks.',
    unavailable: 'Unavailable',
    titleLabel: 'Title',
    workspaceOverrideShort: 'Workspace override',
    unassignedCap: 'Unassigned',
    parkUnassigned: 'Park unassigned',
    skillsShort: 'Skills',
    parentShort: 'Parent',
    modelOverrides: 'Model overrides',
    modelOverrideLabel: 'Model override',
    providerOverrideLabel: 'Provider override',
    optionalProvider: 'Optional provider',
    reasoningEffort: 'Reasoning effort',
    inheritCap: 'Inherit',
    goalTurns: 'Turns and refused hand-offs before it waits for you',
    goalSection: 'Judge',
    goalAgreed: 'The judge agreed',
    goalRefused: 'The judge asks for more',
    goalUnjudged: 'Nobody could judge it',
    goalNoVerdict: 'Nothing was handed in yet',
    goalWhatWasDone: 'What was done',
    goalHandIn: 'Hand in to the judge',
    goalAccept: 'Accept without the judge',
    updateWaiting: 'The last update did not arrive and is tried again',
    updateUnknown: 'The last update may not have arrived; it is not sent again',
    updateHeld: 'A chat that asked about this card is not told yet',
    updateFailed: "The chat's turn for the last update did not complete; it is not run again",
    diagUnavailable: 'not possible now',
    diagChooseAgent: 'Choose an agent',
    diagCopyFailed: command => `Could not copy. The command is: ${command}`,
    updatesOff: 'Updates cannot be sent now',
    taskDetails: 'Task details',
    closeTask: 'Close task',
    loadingTask: 'Loading task…',
    readyUnassignedBanner: 'Ready task is unassigned; it will wait for an available assignee.',
    decisionNeededBanner: 'Decision needed · Unattended execution paused for owner input.',
    saveDescription: 'Save description',
    noDescriptionShort: 'No description',
    discussInChat: 'Discuss result in Chat',
    childResults: 'Child results',
    activitySection: 'Activity',
    workerHistoryTab: 'Worker history',
    activityTab: 'Activity',
    commentsTab: 'Comments',
    postComment: 'Post comment',
    replyAndResume: 'Reply and resume',
    whyTaskWaits: 'Why this task waits:',
    refreshTask: 'Refresh task',
    reviewCurrentWait: 'Review current wait',
    noRunsRecorded: 'No runs recorded',
    statusLabel: 'Status',
    assignProfile: 'Assign profile',
    taskPriority: 'Task priority',
    copyPath: 'Copy path',
    inheritProfile: 'Inherit profile',
    loadModelOptions: 'Load model options',
    addLink: 'Add link',
    notifications: 'Notifications',
    channelLabel: 'Channel',
    subscribeChannel: 'Subscribe channel',
    unsubscribeChannel: 'Unsubscribe channel',
    taskMetadata: 'Task metadata',
    workerControls: 'Worker controls',
    reasonOptional: 'Reason (optional)',
    recoverInterruptedRun: 'Check and recover interrupted run',
    stopAndReassign: 'Stop the worker and reassign',
    wakeDate: 'Goes on by itself',
    parkUntil: 'Park until then',
    changeDate: 'Change the date',
    wakeNow: 'Let it go on now',
    wakesOn: (when: string) => `Waits until ${when}`,
    parkedUntilYou: 'Parked until you let it go on.',
    wakeDateNote: 'On your clock. On that date the card is ready again, or waits for the cards it depends on. It still starts only after you approve it.',
    pauseDispatch: 'Pause dispatch',
    resumeDispatch: 'Resume dispatch',
    boardUnreadable: 'cannot be read',
    boardPaused: 'Dispatch on this board is paused. Nothing on it is proposed or started, not even a card you approved. Resume it from the board actions.',
    reassign: 'Reassign',
    reviewSection: 'Review',
    reviewHandedIn: (who, reviewer) => `Handed in by ${who}` + (reviewer ? ` · reviewer: ${reviewer}` : ''),
    reviewWhatWasDone: 'What was done, for the reviewer',
    reviewSend: 'Send to review',
    reviewReviewer: 'Reviewer',
    reviewNobody: 'Nobody named',
    reviewWhatChanges: 'What has to change',
    reviewRequestChanges: 'Request changes',
    reviewReopen: 'Reopen without a comment',
    reviewAccept: 'Accept as done',
    reviewNote: 'An agent reviews only after you approve it: the one named as reviewer or, when nobody is named, the agent the card is assigned to. If you decide here first, it is not asked.',
    reviewStop: 'Stop the worker and review',
    reviewStopWhy: 'Why you take it from the worker',
    reviewForced: run => `Run #${run} was ended and the card is in review. What the worker already did is not undone.`,
    reviewSentBack: who => `Sent back to ${who}. It starts again only after you approve it.`,
    reviewAccepted: 'Accepted. The card is done.',
    reviewWaiting: 'The card is in review.',
    reviewFolderKept: path => `Its folder is left as it is: ${path}`,
    reviewReviewerAtWork: 'A reviewer is at work on this card. Its verdict will show here; to decide yourself, terminate its run in the worker history and unblock the card.',
    boardOff: 'The board is switched off. Turn on “Owner Kanban board tools” (llm.kanban) in Settings, then come back here.',
    dispatchOff: 'Agents cannot start cards yet. In Settings turn on “Governed Kanban worker dispatch” (llm.kanban_dispatch) and the agent tool loop (llm.tool_loop_enabled). Each card still needs your approval.',
    orchestrationNote: 'The default assignee is chosen for you when you make a card on this page, and for cards made by Specify or Decompose. The orchestrator gets a card that was split, to put the parts together.',
    autoDecomposeNote: (n) => `While its workers are on, the hub plans up to ${n} of the oldest Triage cards a pass with the local model: each becomes one clear card, or linked cards for the agents that fit. None of them starts without your approval. A card that came back to Triage waits for you.`,
    planningUsed: (used, daily) => `Planning requests to the local model today: ${used ?? '?'} of ${daily}.`,
    readFirst: 'Let me read new cards first',
    readFirstNote: 'Cards made by Decompose are blocked until you unblock them.',
    splitInto: (n, held) => `Split into ${n} cards; this one waits for them.${held ? ' Read them, then unblock them to let them start.' : ''}`,
    writtenOut: held => `One piece of work, so it was written out and not split.${held ? ' Read it, then unblock it to let it start.' : ''}`,
    swarm: 'Swarm',
    newSwarm: 'New swarm',
    swarmNote: 'Workers go side by side, the verifier checks what they hand in, and only then the synthesizer writes the answer. Each card waits for your approval before it starts.',
    swarmGoal: 'Goal',
    swarmWorker: n => `Agent of worker ${n}`,
    swarmWorkerTitle: n => `Task of worker ${n}`,
    swarmAddWorker: 'Add a worker',
    swarmRemoveWorker: n => `Remove worker ${n}`,
    swarmVerifier: 'Verifier (not one of the workers)',
    swarmSynthesizer: 'Synthesizer',
    swarmCreate: 'Create swarm',
    swarmState: { open: 'Open', blocked: 'Waits for you', done: 'Done', stopped: 'Stopped' },
    swarmStep: { worker: 'Worker', verifier: 'Verifier', synthesizer: 'Synthesizer' },
    swarmBlackboard: 'Blackboard',
    nobody: 'Nobody',
    specify: 'Specify',
    decompose: 'Decompose',
    taskLog: 'Task log',
    noDurableLog: 'No durable log entries yet.',
    attachmentsHeading: 'Attachments',
    actionsHeading: 'Actions'
  }
}

export const ro: KanbanMessages = {
  nav: 'Kanban',
  openBoard: 'Kanban: Deschide panoul',
  newTaskCommand: 'Kanban: Sarcină nouă',
  countTip: (running, ready) => `Kanban — ${running} în execuție, ${ready} pregătite`,
  col: {
    triage: { label: 'Triaj', help: 'Idei brute — un agent de specificare redactează specificația.' },
    todo: { label: 'De făcut', help: 'Așteaptă dependențe sau încă nealocată.' },
    scheduled: { label: 'Programate', help: 'Așteaptă ora programată de pornire.' },
    ready: { label: 'Pregătite', help: 'Dependențe îndeplinite — alocă un profil și dispecerul o pornește.' },
    running: { label: 'În execuție', help: 'Preluată de un worker — un agent lucrează acum. Setată de dispecer.' },
    blocked: { label: 'Blocate', help: 'Workerul așteaptă răspunsul tău.' },
    review: { label: 'Verificare', help: 'Un agent de revizuire verifică rezultatul. Setată de dispecer.' },
    done: { label: 'Finalizate', help: 'Încheiată; sarcinile dependente devin pregătite.' },
    archived: { label: 'Arhivate', help: 'Ascunse din vederea implicită a panoului.' }
  },
  locked: {
    review: 'Starea Verificare este setată de dispecer când un agent de revizuire preia cardul.',
    running: 'Starea În execuție este setată de dispecer când un worker preia cardul.',
    scheduled: 'Starea Programate cere o dată: deschide cardul și parchează-l acolo. Nu poate fi trasă manual.'
  },
  arcRunning: 'Un agent lucrează la această sarcină acum.',
  arcStale: 'Preluată, dar fără semnal de viață de peste 2 minute — dispecerul o va recupera.',
  title: 'Kanban',
  orchestrationSettings: 'Setări de orchestrare',
  newTask: 'Sarcină nouă',
  filterCards: 'Filtrează cardurile…',
  noMatch: 'Nicio sarcină nu corespunde filtrelor',
  noTasks: 'Nicio sarcină pe acest panou',
  open: 'Deschide',
  select: modifier => `Selectează (${modifier}-clic)`,
  deselect: 'Deselectează',
  moveTo: label => `Mută în ${label}`,
  delete: 'Șterge',
  reviewChecking: 'Un agent de revizuire verifică lucrarea finalizată.',
  attachedTip: name => `${name} este alocat — dispecerul predă sarcina la următorul tic (≤1m).`,
  orchestratorTip: name => `${name} (orchestratorul) preia cardul la următorul tic și scrie specificația.`,
  autoAssignTip: name => `Se alocă automat către „${name}” (kanban.default_assignee) la următorul tic de dispecerizare.`,
  wontRun: 'nu va porni',
  wontRunTip:
    'Cardurile Pregătite pornesc doar după alocarea unui profil. Deschide cardul și alege un responsabil sau configurează un responsabil implicit în setările de orchestrare.',
  noHeartbeat: 'fără semnal de viață',
  expand: label => `Extinde ${label}`,
  collapse: label => `Restrânge ${label}`,
  newTaskIn: label => `Sarcină nouă în ${label}`,
  empty: 'Gol',
  unassigned: 'nealocat',
  filters: 'Filtre',
  allProfiles: 'Toate profilurile',
  allTenants: 'Toți chiriașii',
  showArchived: 'Arată arhivatele',
  groupRunning: 'Grupează În execuție după profil',
  nSelected: n => `${n} selectate`,
  moveToShort: 'Mută în',
  assign: 'Alocă',
  unassignAction: 'Dezaloacă',
  archive: 'Arhivează',
  clearSelection: 'Golește selecția (Esc)',
  refused: 'refuzat',
  bulkFailed: (failed, total, err) => `${failed} din ${total} au eșuat — ${err}. Cardurile eșuate rămân selectate.`,
  titlePlaceholderTriage: 'Idee brută — un agent de specificare o va detalia',
  titlePlaceholder: 'Titlu',
  descPlaceholder: 'Descriere (opțional)',
  priority: 'Prioritate',
  workspace: 'Spațiu de lucru',
  boardDefaultSuffix: ' · implicitul panoului',
  workspaceOverride: 'Cale spațiu de lucru (suprascriere opțională)',
  model: 'Model',
  modelInherit: 'Implicitul profilului',
  modelClear: 'Șterge suprascrierea modelului',
  modelHint: 'Rulează această sarcină pe un anumit model și nivel de gândire. Nesetat folosește modelul profilului alocat.',
  workspaceInherit: 'Moștenește directorul proiectului asociat panoului',
  workspaceInheritDir: dir => `Lasă gol pentru a moșteni ${dir}`,
  workspaceInheritGeneric: 'Lasă gol pentru a moșteni directorul proiectului asociat panoului.',
  assignee: 'Responsabil',
  defaultOption: name => `${name} (implicit)`,
  parkedOption: 'nealocat (parcat — nu va porni)',
  skills: 'Abilități (separate prin virgulă)',
  skillsPlaceholder: 'translation, github',
  parent: 'Părinte (blochează până la finalizare)',
  noParent: '— fără părinte —',
  goalMode: 'Mod obiectiv (workerul continuă până când un arbitru confirmă finalizarea)',
  creating: 'Se creează…',
  createTask: 'Creează sarcina',
  cancel: 'Anulează',
  save: 'Salvează',
  estimate: 'Estimează',
  estimateEffort: 'Estimează efortul',
  estimating: 'Se estimează…',
  reEstimate: 'Reestimează',
  makesModelCall: 'apelează un model',
  estimateTip: 'Estimare orientativă de tokeni și complexitate prin modelul auxiliar — apelează un model.',
  estimateTipLong: 'Rulează un apel scurt către modelul auxiliar pentru a estima tokenii și complexitatea. Ghid orientativ, nu factură.',
  roughEstimate: 'Estimare orientativă',
  tokUnit: 'tok',
  couldNotEstimate: 'Nu s-a putut estima',
  complexity: { S: 'Mică', M: 'Medie', L: 'Mare' },
  introBody:
    'Nu tu rulezi cardurile — agenții o fac. Pune un card în Pregătite cu un responsabil și un agent îl preia în cel mult un minut. Fără responsabil, nu pornește. Triaj: un agent rescrie mai întâi ideea într-o sarcină clară. De făcut: așteaptă alte carduri. Programate: așteaptă un cronometru. În execuție și Verificare: benzile agenților, fără intervenție manuală. Blocate: așteaptă decizia ta. Rezultatele revin pe card.',
  introGotIt: 'Am înțeles',
  evtCreated: (where, assignee) =>
    `creată${where ? ` în ${where}` : ''}${assignee ? ` · alocată către ${assignee}` : ''}`,
  evtMovedTo: col => `mutată în ${col}`,
  evtParentReopened: parent => `părintele ${parent} a fost redeschis`,
  evtAssignedTo: assignee => `alocată către ${assignee}`,
  evtUnassigned: 'dezalocată',
  evtCommentBy: author => `comentariu de la ${author}`,
  evtClaimedReview: 'preluată de un agent de revizuire',
  evtClaimedWorker: 'preluată de un worker',
  evtWorkerStarted: 'worker pornit',
  evtCompleted: 'finalizată',
  evtBlocked: 'blocată — necesită intervenție umană',
  evtUnblocked: col => `deblocată${col ? ` → ${col}` : ' → Pregătite'}`,
  evtReclaimed: 'recuperată — readusă în coadă',
  evtSpecified: 'specificație scrisă de agentul de triaj',
  evtPromoted: 'dependențe finalizate — promovată în Pregătite',
  evtScheduled: 'programată pentru mai târziu',
  evtArchived: 'arhivată',
  evtReprioritized: priority => `prioritate setată la ${priority}`,
  someone: 'cineva',
  metaPriority: 'Prioritate',
  metaTenant: 'Chiriaș',
  metaCreatedBy: 'Creată de',
  metaCreated: 'Creată',
  metaWorkerPid: 'PID worker',
  readyUnassignedTitle: 'Pregătită, dar nealocată — acest card nu va porni.',
  readyUnassignedBody:
    'Dispecerul preia doar cardurile Pregătite care au un responsabil. Alege un profil în câmpul Responsabil de mai sus (sau setează un responsabil implicit în setările de orchestrare) și va porni într-un minut.',
  diagnosticsN: n => `Diagnostice · ${n}`,
  commandCopied: 'Comandă copiată',
  description: 'Descriere',
  editDescription: 'Editează descrierea',
  cancelEdit: 'Anulează editarea',
  noDescription: 'Nicio descriere încă.',
  result: 'Rezultat',
  latestSummary: 'Ultimul rezumat',
  noRecordedResult: 'Niciun rezultat înregistrat',
  dependencies: 'Dependențe',
  blockedBy: 'Blocată de',
  blocks: 'Blochează',
  comments: n => `Comentarii · ${n}`,
  commentsHelpRunning:
    'Această sarcină este în execuție. Nota ta este inclusă în tura curentă a workerului în câteva secunde — fără blocare/deblocare. „Repune în coadă cu notă” repornește sarcina de la zero cu nota ta în context.',
  commentsHelp:
    'Comentariile sunt adăugate în firul sarcinii. Când un worker preia sarcina, le citește ca parte din context.',
  send: 'Trimite',
  comment: 'Comentează',
  messageWorker: 'Trimite mesaj workerului în execuție…',
  addComment: 'Adaugă un comentariu…',
  deliveredLive: 'Livrat workerului în execuție în câteva secunde.',
  requeueWithNote: 'Repune în coadă cu notă',
  notePosted: 'Notă adăugată — worker repus în coadă',
  activity: n => `Activitate · ${n}`,
  runs: n => `Rulări · ${n}`,
  workerLog: 'Jurnal worker',
  workerLogTail: 'Jurnal worker · final',
  attachments: n => `Atașamente · ${n}`,
  noAttachments: 'Niciun atașament încă.',
  uploadAttachment: 'Încarcă atașament',
  taskActions: 'Acțiuni sarcină',
  copyTaskId: 'Copiază ID-ul sarcinii',
  copyTitle: 'Copiază titlul',
  copiedId: id => `Copiat ${id}`,
  copiedTitle: 'Titlu copiat',
  close: 'Închide',
  working: 'lucrează',
  board: 'Panou',
  newBoard: 'Panou nou',
  switchBoard: 'Schimbă panoul',
  newBoardDots: 'Panou nou…',
  exportDots: 'Exportă…',
  importDots: 'Importă…',
  renameDots: 'Redenumește…',
  settingsDots: 'Setări…',
  exportBoardTitle: 'Exportă panoul…',
  importBoardTitle: 'Importă panoul…',
  boardExported: path => `Panou exportat în ${path}`,
  boardImported: name => `Importat ${name}`,
  boardImportedAs: slug => `Numele era deja folosit — importat ca ${slug}`,
  renameBoardTitle: 'Redenumește panoul',
  deleteBoardTitle: name => `Ștergi „${name}”?`,
  deleteBoardConfirm: 'Panoul este arhivat, nu șters — sarcinile și atașamentele rămân pe disc și pot fi restaurate.',
  boardArchived: path => `Panou arhivat în ${path}`,
  boardSettingsFor: name => `Setări panou — ${name}`,
  name: 'Nume',
  boardNamePlaceholder: 'Numele panoului',
  slug: slug => `slug: ${slug}`,
  project: 'Proiect',
  noProject: 'Fără proiect (sandbox-uri temporare)',
  projectHintPre:
    'Sarcinile noi rulează în depozitul proiectului (un worktree pe sarcină); fiecare sarcină își poate suprascrie spațiul de lucru la creare. Gestionează proiectele cu ',
  projectHintCmd: 'nerva project',
  createBoard: 'Creează panoul',
  orchestratorProfile: 'Profil orchestrator',
  defaultAssignee: 'Responsabil implicit',
  defaultParen: '(implicit)',
  autoDecompose: 'Descompune automat sarcinile din triaj',
  profileDescriptions: 'Descrieri profiluri',
  profileDescriptionsHint:
    'Descrierile ghidează rutarea descompunătorului. Generează-le automat cu modelul auxiliar sau scrie-le manual.',
  profileGoodAt: 'La ce se pricepe acest profil?',
  auto: 'Auto',
  notify: {
    completedTitle: 'Sarcină finalizată',
    blockedTitle: 'Sarcină blocată — necesită răspunsul tău',
    blockLoopTitle: 'Sarcină trimisă în triaj — necesită o decizie',
    gaveUpTitle: 'Sarcină oprită',
    gaveUpBody: 'Nerva nu a putut finaliza această sarcină. Deschide Kanban pentru detalii și realocare.',
    crashedTitle: 'Sarcina a întâmpinat o eroare — Nerva va reîncerca automat',
    timedOutTitle: 'Sarcina a durat prea mult — Nerva va reîncerca automat',
    openKanban: 'Deschide Kanban',
    artifacts: (n: number) => `${n} artefacte`
  },
  ui: {
    lockedLaneError: 'Acea bandă este gestionată de fluxul workerului.',
    confirmDeleteTask: 'Ștergi această sarcină?',
    confirmDeleteSelected: n => `Ștergi ${n} sarcini selectate?`,
    statsAndDiagnostics: 'Statistici și diagnostice',
    statsAndDiagnosticsRegion: 'Statistici și diagnostice',
    dismissError: 'Închide eroarea',
    activeWorkers: 'Workeri activi',
    loadingActiveWorkers: 'Se încarcă workerii activi…',
    activeWorkersUnavailable: 'Workeri activi indisponibili.',
    noActiveWorkers: 'Niciun worker activ în execuție',
    boardStats: 'Statistici panou',
    oldestReadyWait: val => `Cea mai veche așteptare în Pregătite: ${val}`,
    none: 'niciuna',
    noStatsLoaded: 'Nicio statistică încărcată',
    diagnosticsCount: n => `Diagnostice (${n})`,
    diagnosticSeverity: 'Severitate diagnostic',
    allSeverities: 'Toate severitățile',
    severityWarningPlus: 'Avertisment+',
    severityErrorPlus: 'Eroare+',
    severityCritical: 'Critică',
    noActiveDiagnostics: 'Niciun diagnostic activ',
    dispatchBusy: 'Dispecerul este ocupat; nu a fost pusă în coadă nicio cerere nouă.',
    dispatchNoItems: 'Niciun element în coadă returnat.',
    boardSettings: 'Setări panou',
    archiveBoard: 'Arhivează panoul',
    exportBoard: 'Exportă panoul',
    importBoard: 'Importă panoul',
    saveBoard: 'Salvează panoul',
    saveName: 'Salvează numele',
    exportArchive: 'Exportă arhiva',
    importArchive: 'Importă arhiva',
    moreBoardActions: 'Mai multe acțiuni pentru panou',
    setActiveBoard: 'Setează panoul activ',
    activeServerBoardSet: slug => `Panoul activ pe server a fost setat la ${slug}.`,
    archiveConfirm: name => `Arhivezi ${name}? Acest panou poate fi recuperat din datele panourilor arhivate.`,
    exportOutputPath: 'Cale fișier export',
    exportOutputPlaceholder: 'Cale implicită a arhivei în spațiul izolat',
    includeAttachments: 'Include atașamentele',
    includeWorkerLogs: 'Include jurnalele workerilor',
    archivePath: 'Cale arhivă',
    slugOverride: 'Suprascriere slug',
    slugOverridePlaceholder: 'Slug opțional pentru panou',
    switchAfterImport: 'Comută după import',
    defaultWorkdir: 'Director implicit de lucru',
    inheritProjectPath: 'Moștenește calea principală a proiectului',
    noProjectShort: 'Fără proiect',
    boardSettingsNote: 'Proiectul și directorul de lucru devin spațiul implicit al acestui panou doar după ce serverul acceptă actualizarea.',
    tasksCount: n => `${n} sarcini`,
    searchTasks: 'Caută sarcini',
    orchestration: 'Orchestrare',
    requestDispatch: 'Cere dispecerizare',
    loadingBoard: 'Se încarcă panoul Kanban…',
    kanbanBoardRegion: 'Panou Kanban',
    selectedTasksToolbar: 'Sarcini selectate',
    moveSelected: 'Mută selecția',
    assignSelected: 'Alocă selecția',
    deleteSelected: 'Șterge selecția',
    boardWorkspace: dir => `Spațiu de lucru panou: ${dir}`,
    defaultAssigneeFooter: who => `Responsabil implicit: ${who}`,
    autoDecomposeShort: 'Descompunere automată',
    registeredProfiles: 'Profiluri înregistrate',
    registeredProfilesReadonly: 'Profilurile înregistrate sunt doar în citire aici. Le poți aloca sarcinilor.',
    unavailable: 'Indisponibil',
    titleLabel: 'Titlu',
    workspaceOverrideShort: 'Suprascriere spațiu de lucru',
    unassignedCap: 'Nealocat',
    parkUnassigned: 'Parchează nealocată',
    skillsShort: 'Abilități',
    parentShort: 'Părinte',
    modelOverrides: 'Suprascrieri model',
    modelOverrideLabel: 'Suprascriere model',
    providerOverrideLabel: 'Suprascriere furnizor',
    optionalProvider: 'Furnizor opțional',
    reasoningEffort: 'Efort de raționament',
    inheritCap: 'Moștenește',
    goalTurns: 'Ture și predări refuzate până când te așteaptă',
    goalSection: 'Arbitru',
    goalAgreed: 'Arbitrul a fost de acord',
    goalRefused: 'Arbitrul cere mai mult',
    goalUnjudged: 'Nu a putut fi judecat',
    goalNoVerdict: 'Încă nu s-a predat nimic',
    goalWhatWasDone: 'Ce s-a făcut',
    goalHandIn: 'Predă arbitrului',
    goalAccept: 'Acceptă fără arbitru',
    updateWaiting: 'Ultima actualizare nu a ajuns și se încearcă din nou',
    updateUnknown: 'Ultima actualizare poate nu a ajuns; nu se trimite din nou',
    updateHeld: 'O conversație care a întrebat de acest card nu a aflat încă',
    updateFailed: 'Răspunsul conversației la ultima actualizare nu s-a încheiat; nu se reia',
    diagUnavailable: 'nu se poate acum',
    diagChooseAgent: 'Alege un agent',
    diagCopyFailed: command => `Nu s-a putut copia. Comanda este: ${command}`,
    updatesOff: 'Acum nu se pot trimite actualizări',
    taskDetails: 'Detalii sarcină',
    closeTask: 'Închide sarcina',
    loadingTask: 'Se încarcă sarcina…',
    readyUnassignedBanner: 'Sarcina Pregătită este nealocată; va aștepta un responsabil disponibil.',
    decisionNeededBanner: 'Decizie necesară · Execuția autonomă este oprită pentru răspunsul proprietarului.',
    saveDescription: 'Salvează descrierea',
    noDescriptionShort: 'Nicio descriere',
    discussInChat: 'Discută rezultatul în Chat',
    childResults: 'Rezultate sub-sarcini',
    activitySection: 'Activitate',
    workerHistoryTab: 'Istoric worker',
    activityTab: 'Activitate',
    commentsTab: 'Comentarii',
    postComment: 'Publică comentariul',
    replyAndResume: 'Răspunde și reia',
    whyTaskWaits: 'De ce așteaptă această sarcină:',
    refreshTask: 'Reîmprospătează sarcina',
    reviewCurrentWait: 'Verifică așteptarea curentă',
    noRunsRecorded: 'Nicio rulare înregistrată',
    statusLabel: 'Stare',
    assignProfile: 'Alocă profil',
    taskPriority: 'Prioritate sarcină',
    copyPath: 'Copiază calea',
    inheritProfile: 'Moștenește profilul',
    loadModelOptions: 'Încarcă opțiunile de model',
    addLink: 'Adaugă legătură',
    notifications: 'Notificări',
    channelLabel: 'Canal',
    subscribeChannel: 'Abonează canalul',
    unsubscribeChannel: 'Dezabonează canalul',
    taskMetadata: 'Metadate sarcină',
    workerControls: 'Controale worker',
    reasonOptional: 'Motiv (opțional)',
    recoverInterruptedRun: 'Verifică și recuperează rularea întreruptă',
    stopAndReassign: 'Oprește lucrătorul și realocă',
    wakeDate: 'Continuă singur',
    parkUntil: 'Parchează până atunci',
    changeDate: 'Schimbă data',
    wakeNow: 'Lasă-l să continue acum',
    wakesOn: (when: string) => `Așteaptă până la ${when}`,
    parkedUntilYou: 'Parcat până îl lași tu să continue.',
    wakeDateNote: 'După ceasul tău. La acea dată cardul este din nou gata sau așteaptă cardurile de care depinde. Pornește tot numai după ce îl aprobi.',
    pauseDispatch: 'Oprește temporar pornirea lucrului',
    resumeDispatch: 'Reia pornirea lucrului',
    boardUnreadable: 'nu poate fi citită',
    boardPaused: 'Pornirea lucrului pe acest panou este oprită temporar. Nimic nu se propune și nu pornește, nici un card aprobat de tine. O reiei din acțiunile panoului.',
    reassign: 'Realocă',
    reviewSection: 'Revizie',
    reviewHandedIn: (who, reviewer) => `Predat de ${who}` + (reviewer ? ` · revizor: ${reviewer}` : ''),
    reviewWhatWasDone: 'Ce s-a făcut, pentru revizor',
    reviewSend: 'Trimite la revizie',
    reviewReviewer: 'Revizor',
    reviewNobody: 'Nimeni numit',
    reviewWhatChanges: 'Ce trebuie schimbat',
    reviewRequestChanges: 'Cere modificări',
    reviewReopen: 'Redeschide fără comentariu',
    reviewAccept: 'Acceptă ca finalizat',
    reviewNote: 'Un agent revizuiește doar după ce aprobi: cel numit revizor sau, dacă nu e numit nimeni, agentul căruia îi este alocat cardul. Dacă decizi aici mai întâi, nu mai este întrebat.',
    reviewStop: 'Oprește lucrătorul și trimite la revizie',
    reviewStopWhy: 'De ce îl iei de la lucrător',
    reviewForced: run => `Rularea #${run} a fost încheiată și cardul este în revizie. Ce a făcut deja lucrătorul nu se anulează.`,
    reviewSentBack: who => `Trimis înapoi la ${who}. Pornește din nou doar după ce aprobi.`,
    reviewAccepted: 'Acceptat. Cardul este finalizat.',
    reviewWaiting: 'Cardul este în revizie.',
    reviewFolderKept: path => `Dosarul lui rămâne cum este: ${path}`,
    reviewReviewerAtWork: 'Un revizor lucrează la acest card. Verdictul lui apare aici; ca să decizi tu, încheie rularea din istoricul lucrătorului și deblochează cardul.',
    boardOff: 'Panoul este oprit. Pornește „Owner Kanban board tools” (llm.kanban) în Setări, apoi revino aici.',
    dispatchOff: 'Agenții nu pot începe încă sarcini. În Setări pornește „Governed Kanban worker dispatch” (llm.kanban_dispatch) și bucla de unelte (llm.tool_loop_enabled). Fiecare card cere în continuare aprobarea ta.',
    orchestrationNote: 'Responsabilul implicit este ales când creezi un card pe această pagină și pentru cardurile făcute de Specifică sau Descompune. Orchestratorul primește cardul împărțit, ca să pună părțile laolaltă.',
    autoDecomposeNote: (n) => `Cât timp workerii sunt porniți, hub-ul planifică la fiecare trecere până la ${n} dintre cele mai vechi carduri din Triaj, cu modelul local: fiecare devine un card clar sau carduri legate, pentru agenții potriviți. Niciunul nu pornește fără aprobarea ta. Un card care s-a întors în Triaj te așteaptă pe tine.`,
    planningUsed: (used, daily) => `Cereri de planificare către modelul local azi: ${used ?? '?'} din ${daily}.`,
    readFirst: 'Vreau să citesc întâi cardurile noi',
    readFirstNote: 'Cardurile făcute de Descompune sunt blocate până le deblochezi.',
    splitInto: (n, held) => `Împărțit în ${n} carduri; acesta le așteaptă.${held ? ' Citește-le, apoi deblochează-le ca să pornească.' : ''}`,
    writtenOut: held => `E o singură lucrare, așa că a fost scris clar și nu a fost împărțit.${held ? ' Citește-l, apoi deblochează-l ca să pornească.' : ''}`,
    swarm: 'Roi',
    newSwarm: 'Roi nou',
    swarmNote: 'Workerii lucrează în paralel, verificatorul controlează ce predau, și abia apoi sintetizatorul scrie răspunsul. Fiecare card așteaptă aprobarea ta înainte să pornească.',
    swarmGoal: 'Obiectiv',
    swarmWorker: n => `Agentul workerului ${n}`,
    swarmWorkerTitle: n => `Sarcina workerului ${n}`,
    swarmAddWorker: 'Adaugă un worker',
    swarmRemoveWorker: n => `Scoate workerul ${n}`,
    swarmVerifier: 'Verificator (nu unul dintre workeri)',
    swarmSynthesizer: 'Sintetizator',
    swarmCreate: 'Creează roiul',
    swarmState: { open: 'Deschis', blocked: 'Te așteaptă', done: 'Gata', stopped: 'Oprit' },
    swarmStep: { worker: 'Worker', verifier: 'Verificator', synthesizer: 'Sintetizator' },
    swarmBlackboard: 'Tablă comună',
    nobody: 'Nimeni',
    specify: 'Specifică',
    decompose: 'Descompune',
    taskLog: 'Jurnal sarcină',
    noDurableLog: 'Nicio înregistrare durabilă în jurnal încă.',
    attachmentsHeading: 'Atașamente',
    actionsHeading: 'Acțiuni'
  }
}

const ja: KanbanMessages = {
  nav: 'カンバン',
  openBoard: 'カンバン: ボードを開く',
  newTaskCommand: 'カンバン: 新しいタスク',
  countTip: (running, ready) => `カンバン — 実行中 ${running}、待機 ${ready}`,
  col: {
    triage: { label: 'トリアージ', help: '生のアイデア — スペシファイアが仕様に整えます。' },
    todo: { label: 'Todo', help: '依存関係の待ち、または未割り当て。' },
    scheduled: { label: 'スケジュール', help: '予定時刻を待っています。' },
    ready: { label: 'Ready', help: '依存関係が解決済み — プロフィールを割り当てるとディスパッチャが実行します。' },
    running: { label: '実行中', help: 'ワーカーが取得済み — エージェントが作業中。ディスパッチャが設定します。' },
    blocked: { label: 'ブロック', help: 'ワーカーが人間の入力を求めています。' },
    review: { label: 'レビュー', help: 'レビューエージェントが作業を確認中。ディスパッチャが設定します。' },
    done: { label: '完了', help: '完了。依存する子タスクが Ready になります。' },
    archived: { label: 'アーカイブ', help: 'デフォルトのボード表示から非表示。' }
  },
  locked: {
    review: 'レビューは、レビューエージェントがカードを取得するとディスパッチャによって設定されます。',
    running: '実行中は、ワーカーがカードを取得するとディスパッチャによって設定されます。',
    scheduled: 'スケジュールには日時が必要です。カードを開いてそこで保留にしてください。ドラッグでは移動できません。'
  },
  arcRunning: 'エージェントが現在作業中です。',
  arcStale: '取得済みですが、2分以上ワーカーのハートビートがありません — ディスパッチャが再取得します。',
  title: 'カンバン',
  orchestrationSettings: 'オーケストレーション設定',
  newTask: '新しいタスク',
  filterCards: 'カードを絞り込み…',
  noMatch: 'フィルタに一致するタスクはありません',
  noTasks: 'このボードにタスクはありません',
  open: '開く',
  select: modifier => `選択（${modifier}クリック）`,
  deselect: '選択解除',
  moveTo: label => `${label} へ移動`,
  delete: '削除',
  reviewChecking: 'レビューエージェントが完了した作業を確認中です。',
  attachedTip: name => `${name} が担当 — ディスパッチャが次のティック（≤1分）で引き渡します。`,
  orchestratorTip: name => `${name}（オーケストレーター）が次のティックでこれを取得し、仕様を書きます。`,
  autoAssignTip: name => `次のディスパッチティックで「${name}」（kanban.default_assignee）に自動割り当てされます。`,
  wontRun: '実行されません',
  wontRunTip:
    'Ready のカードはプロフィールが割り当てられて初めて実行されます。カードを開いて担当を設定するか、オーケストレーション設定でデフォルトの担当を設定してください。',
  noHeartbeat: 'ハートビートなし',
  expand: label => `${label} を展開`,
  collapse: label => `${label} を折りたたむ`,
  newTaskIn: label => `${label} に新しいタスク`,
  empty: '空',
  unassigned: '未割り当て',
  filters: 'フィルタ',
  allProfiles: 'すべてのプロフィール',
  allTenants: 'すべてのテナント',
  showArchived: 'アーカイブを表示',
  groupRunning: '実行中をプロフィールでグループ化',
  nSelected: n => `${n} 件選択中`,
  moveToShort: '移動',
  assign: '割り当て',
  unassignAction: '割り当て解除',
  archive: 'アーカイブ',
  clearSelection: '選択をクリア（Esc）',
  refused: '拒否されました',
  bulkFailed: (failed, total, err) => `${total} 件中 ${failed} 件が失敗 — ${err}。失敗したカードは選択されたままです。`,
  titlePlaceholderTriage: '大まかなアイデア — スペシファイアが具体化します',
  titlePlaceholder: 'タイトル',
  descPlaceholder: '説明（任意）',
  priority: '優先度',
  workspace: 'ワークスペース',
  boardDefaultSuffix: '・ボード既定',
  workspaceOverride: 'ワークスペースパス（任意の上書き）',
  model: 'モデル',
  modelInherit: 'プロファイル既定',
  modelClear: 'モデル指定を解除',
  modelHint: 'このタスクを特定のモデルと思考深度で実行します。未設定なら担当プロファイルの設定を使用します。',
  workspaceInherit: 'ボードのプロジェクトディレクトリを継承',
  workspaceInheritDir: dir => `空欄にすると ${dir} を継承します`,
  workspaceInheritGeneric: '空欄にするとボードのプロジェクトディレクトリを継承します。',
  assignee: '担当',
  defaultOption: name => `${name}（既定）`,
  parkedOption: '未割り当て（保留 — 実行されません）',
  skills: 'スキル（カンマ区切り）',
  skillsPlaceholder: 'translation, github',
  parent: '親（完了するまでブロック）',
  noParent: '— 親なし —',
  goalMode: 'ゴールモード（ジャッジが完了と認めるまでワーカーがループ）',
  creating: '作成中…',
  createTask: 'タスクを作成',
  cancel: 'キャンセル',
  save: '保存',
  estimate: '見積もり',
  estimateEffort: '工数を見積もり',
  estimating: '見積もり中…',
  reEstimate: '再見積もり',
  makesModelCall: 'モデル呼び出しあり',
  estimateTip: '補助モデルによるトークン数と複雑度の概算 — モデル呼び出しを行います。',
  estimateTipLong: '補助モデルを呼び出してトークン数と複雑度を概算します。目安であり、請求ではありません。',
  roughEstimate: '概算',
  tokUnit: 'tok',
  couldNotEstimate: '見積もりできませんでした',
  complexity: { S: '小', M: '中', L: '大' },
  introBody:
    'カードはあなたではなくエージェントが実行します。担当を設定したカードを Ready に置くと、1分以内にエージェントが取得します。担当がなければ実行されません。トリアージ: エージェントがまずアイデアを適切なタスクに書き直します。Todo: 他のカード待ち。スケジュール: タイマー待ち。実行中とレビュー: エージェントのレーンなので手を出さないでください。ブロック: あなたの対応待ちです。結果はカードに戻ってきます。',
  introGotIt: '了解',
  evtCreated: (where, assignee) => `作成${where ? `（${where}）` : ''}${assignee ? `・${assignee} に割り当て` : ''}`,
  evtMovedTo: col => `${col} へ移動`,
  evtParentReopened: parent => `親 ${parent} が再オープン`,
  evtAssignedTo: assignee => `${assignee} に割り当て`,
  evtUnassigned: '割り当て解除',
  evtCommentBy: author => `${author} のコメント`,
  evtClaimedReview: 'レビューエージェントが取得',
  evtClaimedWorker: 'ワーカーが取得',
  evtWorkerStarted: 'ワーカー開始',
  evtCompleted: '完了',
  evtBlocked: 'ブロック — 人間の入力が必要',
  evtUnblocked: col => `ブロック解除${col ? ` → ${col}` : ' → Ready'}`,
  evtReclaimed: '再取得 — キューに戻しました',
  evtSpecified: 'トリアージエージェントが仕様を作成',
  evtPromoted: '依存関係が完了 — Ready に昇格',
  evtScheduled: '後で実行するようスケジュール',
  evtArchived: 'アーカイブ済み',
  evtReprioritized: priority => `優先度を ${priority} に設定`,
  someone: '誰か',
  metaPriority: '優先度',
  metaTenant: 'テナント',
  metaCreatedBy: '作成者',
  metaCreated: '作成',
  metaWorkerPid: 'ワーカー PID',
  readyUnassignedTitle: 'Ready ですが未割り当て — このカードは実行されません。',
  readyUnassignedBody:
    'ディスパッチャは担当のある Ready カードのみ取得します。上の担当フィールドでプロフィールを選ぶ（またはオーケストレーション設定でデフォルトの担当を設定する）と、1分以内に実行されます。',
  diagnosticsN: n => `診断・${n}`,
  commandCopied: 'コマンドをコピーしました',
  description: '説明',
  editDescription: '説明を編集',
  cancelEdit: '編集をキャンセル',
  noDescription: 'まだ説明はありません。',
  result: '結果',
  latestSummary: '最新のサマリー',
  noRecordedResult: '記録された結果はありません',
  dependencies: '依存関係',
  blockedBy: 'ブロック元',
  blocks: 'ブロック先',
  comments: n => `コメント・${n}`,
  commentsHelpRunning:
    'このタスクは実行中です。あなたのメモは数秒以内にワーカーの現在のターンに取り込まれます — ブロック/解除の操作は不要です。「メモを付けて再キュー」を選ぶと、メモを文脈に含めてタスクを最初からやり直します。',
  commentsHelp:
    'コメントはタスクのスレッドに追加されます。ワーカーがタスクを取得すると、文脈の一部として読み込みます。',
  send: '送信',
  comment: 'コメント',
  messageWorker: '実行中のワーカーにメッセージ…',
  addComment: 'コメントを追加…',
  deliveredLive: '数秒以内に実行中のワーカーへ届きます。',
  requeueWithNote: 'メモを付けて再キュー',
  notePosted: 'メモを投稿しました — ワーカーを再キューしました',
  activity: n => `アクティビティ・${n}`,
  runs: n => `実行・${n}`,
  workerLog: 'ワーカーログ',
  workerLogTail: 'ワーカーログ・末尾',
  attachments: n => `添付・${n}`,
  noAttachments: 'まだ添付はありません。',
  uploadAttachment: '添付をアップロード',
  taskActions: 'タスクの操作',
  copyTaskId: 'タスク ID をコピー',
  copyTitle: 'タイトルをコピー',
  copiedId: id => `${id} をコピーしました`,
  copiedTitle: 'タイトルをコピーしました',
  close: '閉じる',
  working: '作業中',
  board: 'ボード',
  newBoard: '新しいボード',
  switchBoard: 'ボードを切り替え',
  newBoardDots: '新しいボード…',
  exportDots: 'エクスポート…',
  importDots: 'インポート…',
  renameDots: '名前を変更…',
  settingsDots: '設定…',
  exportBoardTitle: 'ボードをエクスポート…',
  importBoardTitle: 'ボードをインポート…',
  boardExported: path => `ボードを ${path} にエクスポートしました`,
  boardImported: name => `${name} をインポートしました`,
  boardImportedAs: slug => `その名前は使用中のため ${slug} としてインポートしました`,
  renameBoardTitle: 'ボード名を変更',
  deleteBoardTitle: name => `「${name}」を削除しますか？`,
  deleteBoardConfirm: 'ボードは消去されずアーカイブされます。タスクと添付ファイルはディスクに残り、復元できます。',
  boardArchived: path => `ボードを ${path} にアーカイブしました`,
  boardSettingsFor: name => `ボード設定 — ${name}`,
  name: '名前',
  boardNamePlaceholder: 'ボード名',
  slug: slug => `slug: ${slug}`,
  project: 'プロジェクト',
  noProject: 'プロジェクトなし（スクラッチのサンドボックス）',
  projectHintPre:
    '新しいタスクはプロジェクトのリポジトリで実行されます（タスクごとに worktree）。各タスクは作成時にワークスペースを上書きできます。プロジェクトの管理は ',
  projectHintCmd: 'nerva project',
  createBoard: 'ボードを作成',
  orchestratorProfile: 'オーケストレータープロフィール',
  defaultAssignee: 'デフォルトの担当',
  defaultParen: '（既定）',
  autoDecompose: 'トリアージタスクを自動分解',
  profileDescriptions: 'プロフィールの説明',
  profileDescriptionsHint:
    '説明はデコンポーザーのルーティングを導きます。補助モデルで自動生成するか、自分で書いてください。',
  profileGoodAt: 'このプロフィールの得意分野は？',
  auto: '自動',
  notify: {
    completedTitle: 'タスク完了',
    blockedTitle: 'タスクがブロック中 — 入力が必要です',
    blockLoopTitle: 'タスクをトリアージへ移動 — 判断が必要です',
    gaveUpTitle: 'タスクが停止しました',
    gaveUpBody: 'Nerva はこのタスクを完了できませんでした。かんばんを開いて原因を確認し、再割り当てしてください。',
    crashedTitle: 'タスクで問題が発生 — Nerva が自動で再試行します',
    timedOutTitle: 'タスクに時間がかかりすぎました — Nerva が自動で再試行します',
    openKanban: 'かんばんを開く',
    artifacts: (n: number) => `成果物 ${n} 件`
  },
  ui: {
    lockedLaneError: 'そのレーンはワーカーのワークフローで管理されています。',
    confirmDeleteTask: 'このタスクを削除しますか？',
    confirmDeleteSelected: n => `選択した ${n} 件のタスクを削除しますか？`,
    statsAndDiagnostics: '統計と診断',
    statsAndDiagnosticsRegion: '統計と診断',
    dismissError: 'エラーを閉じる',
    activeWorkers: '稼働中のワーカー',
    loadingActiveWorkers: '稼働中のワーカーを読み込み中…',
    activeWorkersUnavailable: '稼働中のワーカーを取得できません。',
    noActiveWorkers: '実行中のワーカーはありません',
    boardStats: 'ボード統計',
    oldestReadyWait: val => `最長 Ready 待機: ${val}`,
    none: 'なし',
    noStatsLoaded: '統計は未読み込みです',
    diagnosticsCount: n => `診断 (${n})`,
    diagnosticSeverity: '診断の重大度',
    allSeverities: 'すべての重大度',
    severityWarningPlus: '警告以上',
    severityErrorPlus: 'エラー以上',
    severityCritical: '重大',
    noActiveDiagnostics: 'アクティブな診断はありません',
    dispatchBusy: 'ディスパッチャは処理中のため、新しい要求は追加されませんでした。',
    dispatchNoItems: 'キュー項目はありません。',
    boardSettings: 'ボード設定',
    archiveBoard: 'ボードをアーカイブ',
    exportBoard: 'ボードをエクスポート',
    importBoard: 'ボードをインポート',
    saveBoard: 'ボードを保存',
    saveName: '名前を保存',
    exportArchive: 'アーカイブを出力',
    importArchive: 'アーカイブを取込',
    moreBoardActions: 'その他のボード操作',
    setActiveBoard: 'アクティブなボードに設定',
    activeServerBoardSet: slug => `サーバーのアクティブボードを ${slug} に設定しました。`,
    archiveConfirm: name => `${name} をアーカイブしますか？アーカイブ済みデータから復元できます。`,
    exportOutputPath: 'エクスポート出力パス',
    exportOutputPlaceholder: '既定のスコープ内アーカイブパス',
    includeAttachments: '添付ファイルを含める',
    includeWorkerLogs: 'ワーカーログを含める',
    archivePath: 'アーカイブパス',
    slugOverride: 'スラッグ上書き',
    slugOverridePlaceholder: '任意のボードスラッグ',
    switchAfterImport: 'インポート後に切り替え',
    defaultWorkdir: '既定の作業ディレクトリ',
    inheritProjectPath: 'プロジェクトのプライマリパスを継承',
    noProjectShort: 'プロジェクトなし',
    boardSettingsNote: 'プロジェクトと作業ディレクトリは、サーバーが更新を受理した後にこのボードの既定ワークスペースになります。',
    tasksCount: n => `${n} 件のタスク`,
    searchTasks: 'タスクを検索',
    orchestration: 'オーケストレーション',
    requestDispatch: 'ディスパッチ要求',
    loadingBoard: 'かんばんボードを読み込み中…',
    kanbanBoardRegion: 'かんばんボード',
    selectedTasksToolbar: '選択中のタスク',
    moveSelected: '選択項目を移動',
    assignSelected: '選択項目を割り当て',
    deleteSelected: '選択項目を削除',
    boardWorkspace: dir => `ボードワークスペース: ${dir}`,
    defaultAssigneeFooter: who => `既定の担当: ${who}`,
    autoDecomposeShort: '自動分解',
    registeredProfiles: '登録済みプロフィール',
    registeredProfilesReadonly: '登録済みプロフィールはここでは読み取り専用です。タスクへの割り当ては可能です。',
    unavailable: '利用不可',
    titleLabel: 'タイトル',
    workspaceOverrideShort: 'ワークスペース上書き',
    unassignedCap: '未割り当て',
    parkUnassigned: '未割り当てで保留',
    skillsShort: 'スキル',
    parentShort: '親タスク',
    modelOverrides: 'モデル上書き',
    modelOverrideLabel: 'モデル上書き',
    providerOverrideLabel: 'プロバイダ上書き',
    optionalProvider: '任意のプロバイダ',
    reasoningEffort: '推論強度',
    inheritCap: '継承',
    goalTurns: 'あなたの確認待ちになるまでのターン数と差し戻し数',
    goalSection: 'ジャッジ',
    goalAgreed: 'ジャッジが完了と認めました',
    goalRefused: 'ジャッジが追加を求めています',
    goalUnjudged: '判定できませんでした',
    goalNoVerdict: 'まだ提出されていません',
    goalWhatWasDone: '行った内容',
    goalHandIn: 'ジャッジに提出',
    goalAccept: 'ジャッジなしで承認',
    updateWaiting: '前回の通知は届かず、再送されます',
    updateUnknown: '前回の通知は届いていない可能性があります。再送されません',
    updateHeld: 'このカードを購読した会話への通知は保留中です',
    updateFailed: '前回の通知に対する会話の応答は完了しませんでした。再実行されません',
    diagUnavailable: '今はできません',
    diagChooseAgent: 'エージェントを選択',
    diagCopyFailed: command => `コピーできませんでした。コマンド: ${command}`,
    updatesOff: '現在、通知を送信できません',
    taskDetails: 'タスク詳細',
    closeTask: 'タスクを閉じる',
    loadingTask: 'タスクを読み込み中…',
    readyUnassignedBanner: 'Ready タスクが未割り当てです。利用可能な担当者を待機します。',
    decisionNeededBanner: '判断が必要 · オーナーの入力待ちのため自動実行を一時停止しています。',
    saveDescription: '説明を保存',
    noDescriptionShort: '説明なし',
    discussInChat: '結果をチャットで相談',
    childResults: '子タスクの結果',
    activitySection: 'アクティビティ',
    workerHistoryTab: 'ワーカー履歴',
    activityTab: 'アクティビティ',
    commentsTab: 'コメント',
    postComment: 'コメントを投稿',
    replyAndResume: '返信して再開',
    whyTaskWaits: '待機理由:',
    refreshTask: 'タスクを更新',
    reviewCurrentWait: '現在の待機を確認',
    noRunsRecorded: '実行記録はありません',
    statusLabel: 'ステータス',
    assignProfile: 'プロフィールを割り当て',
    taskPriority: 'タスク優先度',
    copyPath: 'パスをコピー',
    inheritProfile: 'プロフィールを継承',
    loadModelOptions: 'モデル候補を読み込む',
    addLink: 'リンクを追加',
    notifications: '通知',
    channelLabel: 'チャネル',
    subscribeChannel: 'チャネルを購読',
    unsubscribeChannel: 'チャネル購読を解除',
    taskMetadata: 'タスクメタデータ',
    workerControls: 'ワーカー操作',
    reasonOptional: '理由（任意）',
    recoverInterruptedRun: '中断された実行を確認して回復',
    stopAndReassign: 'ワーカーを停止して再割り当て',
    wakeDate: '自動で再開',
    parkUntil: 'その時まで保留',
    changeDate: '日時を変更',
    wakeNow: '今すぐ再開',
    wakesOn: (when: string) => `${when} まで待機`,
    parkedUntilYou: 'あなたが再開するまで保留中です。',
    wakeDateNote: 'あなたの時計の時刻です。その日時にカードは準備完了に戻るか、依存するカードを待ちます。開始には引き続きあなたの承認が必要です。',
    pauseDispatch: 'ディスパッチを一時停止',
    resumeDispatch: 'ディスパッチを再開',
    boardUnreadable: '読み取れません',
    boardPaused: 'このボードのディスパッチは一時停止中です。承認済みのカードも含め、何も提案・開始されません。ボードの操作から再開できます。',
    reassign: '再割り当て',
    reviewSection: 'レビュー',
    reviewHandedIn: (who, reviewer) => `${who} が提出` + (reviewer ? ` · レビュー担当: ${reviewer}` : ''),
    reviewWhatWasDone: 'レビュー担当への作業内容',
    reviewSend: 'レビューに送る',
    reviewReviewer: 'レビュー担当',
    reviewNobody: '指名なし',
    reviewWhatChanges: '変更が必要な点',
    reviewRequestChanges: '変更を依頼',
    reviewReopen: 'コメントなしで再開',
    reviewAccept: '完了として承認',
    reviewNote: 'エージェントによるレビューは、あなたの承認後にのみ始まります。担当は指名されたレビュー担当、指名がなければカードの担当エージェントです。先にここで判断すれば、依頼されません。',
    reviewStop: 'ワーカーを停止してレビュー',
    reviewStopWhy: 'ワーカーから引き取る理由',
    reviewForced: run => `実行 #${run} を終了し、カードをレビューに移しました。すでに行われた作業は元に戻りません。`,
    reviewSentBack: who => `${who} に差し戻しました。承認後にのみ再開します。`,
    reviewAccepted: '承認しました。カードは完了です。',
    reviewWaiting: 'カードはレビュー中です。',
    reviewFolderKept: path => `フォルダーはそのまま残ります: ${path}`,
    reviewReviewerAtWork: 'レビュー担当が作業中です。結果はここに表示されます。自分で判断するには、ワーカー履歴で実行を終了し、カードのブロックを解除してください。',
    boardOff: 'ボードは無効です。設定で「Owner Kanban board tools」(llm.kanban) を有効にしてから戻ってください。',
    dispatchOff: 'エージェントはまだカードを開始できません。設定で「Governed Kanban worker dispatch」(llm.kanban_dispatch) とツールループ (llm.tool_loop_enabled) を有効にしてください。各カードには引き続き承認が必要です。',
    orchestrationNote: '既定の担当者は、このページで作るカードと、仕様化・分解で作られるカードに使われます。オーケストレーターは分解されたカードを受け取り、結果をまとめます。',
    autoDecomposeNote: (n) => `ワーカーが有効な間、ハブは巡回ごとにトリアージの古いカードを最大 ${n} 件、ローカルモデルで計画します。明確なカード 1 枚、または適したエージェント向けの連結カードになります。承認なしに始まるものはありません。トリアージに戻ったカードはあなたを待ちます。`,
    planningUsed: (used, daily) => `今日のローカルモデルへの計画依頼: ${daily} 件中 ${used ?? '?'} 件。`,
    readFirst: '新しいカードを先に読む',
    readFirstNote: '分解で作られたカードは、ブロックを解除するまで止まっています。',
    splitInto: (n, held) => `${n} 枚のカードに分解しました。このカードはそれらを待ちます。${held ? '読んでからブロックを解除すると始まります。' : ''}`,
    writtenOut: held => `1 つの作業なので、分解せずに書き直しました。${held ? '読んでからブロックを解除すると始まります。' : ''}`,
    swarm: 'スウォーム',
    newSwarm: '新しいスウォーム',
    swarmNote: 'ワーカーが並行して作業し、検証者がその結果を確認し、その後で統合者が答えを書きます。各カードは開始前にあなたの承認を待ちます。',
    swarmGoal: '目標',
    swarmWorker: n => `ワーカー ${n} のエージェント`,
    swarmWorkerTitle: n => `ワーカー ${n} の作業`,
    swarmAddWorker: 'ワーカーを追加',
    swarmRemoveWorker: n => `ワーカー ${n} を削除`,
    swarmVerifier: '検証者（ワーカー以外）',
    swarmSynthesizer: '統合者',
    swarmCreate: 'スウォームを作成',
    swarmState: { open: '進行中', blocked: 'あなたを待っています', done: '完了', stopped: '停止' },
    swarmStep: { worker: 'ワーカー', verifier: '検証者', synthesizer: '統合者' },
    swarmBlackboard: '共有ボード',
    nobody: 'なし',
    specify: '仕様化',
    decompose: '分解',
    taskLog: 'タスクログ',
    noDurableLog: '永続ログはまだありません。',
    attachmentsHeading: '添付ファイル',
    actionsHeading: '操作'
  }
}

const zh: KanbanMessages = {
  nav: '看板',
  openBoard: '看板：打开面板',
  newTaskCommand: '看板：新建任务',
  countTip: (running, ready) => `看板 — 运行中 ${running}、就绪 ${ready}`,
  col: {
    triage: { label: '分诊', help: '原始想法 — 由细化代理整理出规格。' },
    todo: { label: '待办', help: '等待依赖，或未分配。' },
    scheduled: { label: '已排期', help: '等待预定时间到来。' },
    ready: { label: '就绪', help: '依赖已满足 — 分配一个配置档，调度器即会运行它。' },
    running: { label: '运行中', help: '已被工作单元领取 — 有代理在处理。由调度器设置。' },
    blocked: { label: '受阻', help: '工作单元需要人工输入。' },
    review: { label: '审查', help: '审查代理正在检查工作。由调度器设置。' },
    done: { label: '完成', help: '已完成；依赖它的子任务变为就绪。' },
    archived: { label: '已归档', help: '从默认面板视图中隐藏。' }
  },
  locked: {
    review: '审查状态由调度器在审查代理领取卡片时设置。',
    running: '运行中由调度器在工作单元领取卡片时设置。',
    scheduled: '排期需要日期：打开卡片并在其中搁置。无法拖入。'
  },
  arcRunning: '有代理正在处理它。',
  arcStale: '已领取，但超过 2 分钟没有工作单元心跳 — 调度器将重新领取。',
  title: '看板',
  orchestrationSettings: '编排设置',
  newTask: '新建任务',
  filterCards: '筛选卡片…',
  noMatch: '没有符合筛选条件的任务',
  noTasks: '此面板暂无任务',
  open: '打开',
  select: modifier => `选择（${modifier}点击）`,
  deselect: '取消选择',
  moveTo: label => `移动到 ${label}`,
  delete: '删除',
  reviewChecking: '审查代理正在检查已完成的工作。',
  attachedTip: name => `${name} 已接手 — 调度器将在下一个周期（≤1 分钟）移交。`,
  orchestratorTip: name => `${name}（编排者）将在下一个周期领取并撰写规格。`,
  autoAssignTip: name => `将在下一个调度周期自动分配给“${name}”（kanban.default_assignee）。`,
  wontRun: '不会运行',
  wontRunTip: '就绪卡片只有在分配了配置档后才会运行。打开卡片设置负责人，或在编排设置中配置默认负责人。',
  noHeartbeat: '无心跳',
  expand: label => `展开 ${label}`,
  collapse: label => `折叠 ${label}`,
  newTaskIn: label => `在 ${label} 新建任务`,
  empty: '空',
  unassigned: '未分配',
  filters: '筛选',
  allProfiles: '所有配置档',
  allTenants: '所有租户',
  showArchived: '显示已归档',
  groupRunning: '按配置档分组运行中',
  nSelected: n => `已选择 ${n} 个`,
  moveToShort: '移动到',
  assign: '分配',
  unassignAction: '取消分配',
  archive: '归档',
  clearSelection: '清除选择（Esc）',
  refused: '被拒绝',
  bulkFailed: (failed, total, err) => `${total} 个中有 ${failed} 个失败 — ${err}。失败的卡片仍保持选中。`,
  titlePlaceholderTriage: '大致想法 — 细化代理会补全',
  titlePlaceholder: '标题',
  descPlaceholder: '描述（可选）',
  priority: '优先级',
  workspace: '工作区',
  boardDefaultSuffix: '・面板默认',
  workspaceOverride: '工作区路径（可选覆盖）',
  model: '模型',
  modelInherit: '配置文件默认',
  modelClear: '清除模型覆盖',
  modelHint: '让该任务使用指定的模型与思考深度。未设置时使用所指派配置文件自身的设置。',
  workspaceInherit: '继承面板的项目目录',
  workspaceInheritDir: dir => `留空则继承 ${dir}`,
  workspaceInheritGeneric: '留空则继承面板的项目目录。',
  assignee: '负责人',
  defaultOption: name => `${name}（默认）`,
  parkedOption: '未分配（搁置 — 不会运行）',
  skills: '技能（逗号分隔）',
  skillsPlaceholder: 'translation, github',
  parent: '父任务（完成前会阻塞）',
  noParent: '— 无父任务 —',
  goalMode: '目标模式（工作单元循环直到评判代理认可完成）',
  creating: '创建中…',
  createTask: '创建任务',
  cancel: '取消',
  save: '保存',
  estimate: '估算',
  estimateEffort: '估算工作量',
  estimating: '估算中…',
  reEstimate: '重新估算',
  makesModelCall: '会调用模型',
  estimateTip: '由辅助模型对令牌数和复杂度的粗略估算 — 会调用模型。',
  estimateTipLong: '快速调用辅助模型来估算令牌数和复杂度。仅供参考，并非账单。',
  roughEstimate: '粗略估算',
  tokUnit: 'tok',
  couldNotEstimate: '无法估算',
  complexity: { S: '小', M: '中', L: '大' },
  introBody:
    '卡片不由你运行，而是由代理运行。把带有负责人的卡片放入“就绪”，代理会在一分钟内领取。没有负责人就不会运行。分诊：代理先把想法改写成合适的任务。待办：等待其他卡片。已排期：等待计时器。运行中与审查：这是代理的通道，请勿插手。受阻：正在等你。结果会回到卡片上。',
  introGotIt: '知道了',
  evtCreated: (where, assignee) => `已创建${where ? `（${where}）` : ''}${assignee ? `・分配给 ${assignee}` : ''}`,
  evtMovedTo: col => `移动到 ${col}`,
  evtParentReopened: parent => `父任务 ${parent} 已重新打开`,
  evtAssignedTo: assignee => `分配给 ${assignee}`,
  evtUnassigned: '取消分配',
  evtCommentBy: author => `${author} 的评论`,
  evtClaimedReview: '被审查代理领取',
  evtClaimedWorker: '被工作单元领取',
  evtWorkerStarted: '工作单元已启动',
  evtCompleted: '已完成',
  evtBlocked: '受阻 — 需要人工输入',
  evtUnblocked: col => `已解除阻塞${col ? ` → ${col}` : ' → 就绪'}`,
  evtReclaimed: '已重新领取 — 已放回队列',
  evtSpecified: '分诊代理已撰写规格',
  evtPromoted: '依赖已完成 — 提升为就绪',
  evtScheduled: '已排期稍后运行',
  evtArchived: '已归档',
  evtReprioritized: priority => `优先级设为 ${priority}`,
  someone: '某人',
  metaPriority: '优先级',
  metaTenant: '租户',
  metaCreatedBy: '创建者',
  metaCreated: '创建于',
  metaWorkerPid: '工作单元 PID',
  readyUnassignedTitle: '就绪但未分配 — 这张卡片永远不会运行。',
  readyUnassignedBody:
    '调度器只领取有负责人的就绪卡片。在上面的负责人字段选择一个配置档（或在编排设置中设置默认负责人），它会在一分钟内运行。',
  diagnosticsN: n => `诊断・${n}`,
  commandCopied: '命令已复制',
  description: '描述',
  editDescription: '编辑描述',
  cancelEdit: '取消编辑',
  noDescription: '暂无描述。',
  result: '结果',
  latestSummary: '最新摘要',
  noRecordedResult: '未记录结果',
  dependencies: '依赖关系',
  blockedBy: '受阻于',
  blocks: '阻塞',
  comments: n => `评论・${n}`,
  commentsHelpRunning:
    '此任务正在运行。你的备注会在几秒内融入工作单元当前的回合 — 无需阻塞/解除操作。选择“附带备注重新入队”则会带着你的备注从头重跑任务。',
  commentsHelp: '评论会添加到任务讨论串。工作单元领取任务时会将其作为上下文的一部分读取。',
  send: '发送',
  comment: '评论',
  messageWorker: '给运行中的工作单元发消息…',
  addComment: '添加评论…',
  deliveredLive: '几秒内送达运行中的工作单元。',
  requeueWithNote: '附带备注重新入队',
  notePosted: '备注已发布 — 工作单元已重新入队',
  activity: n => `活动・${n}`,
  runs: n => `运行・${n}`,
  workerLog: '工作单元日志',
  workerLogTail: '工作单元日志・末尾',
  attachments: n => `附件・${n}`,
  noAttachments: '暂无附件。',
  uploadAttachment: '上传附件',
  taskActions: '任务操作',
  copyTaskId: '复制任务 ID',
  copyTitle: '复制标题',
  copiedId: id => `已复制 ${id}`,
  copiedTitle: '已复制标题',
  close: '关闭',
  working: '进行中',
  board: '面板',
  newBoard: '新建面板',
  switchBoard: '切换面板',
  newBoardDots: '新建面板…',
  exportDots: '导出…',
  importDots: '导入…',
  renameDots: '重命名…',
  settingsDots: '设置…',
  exportBoardTitle: '导出面板…',
  importBoardTitle: '导入面板…',
  boardExported: path => `面板已导出至 ${path}`,
  boardImported: name => `已导入 ${name}`,
  boardImportedAs: slug => `该名称已被占用，已导入为 ${slug}`,
  renameBoardTitle: '重命名面板',
  deleteBoardTitle: name => `确定删除“${name}”？`,
  deleteBoardConfirm: '面板会被归档而非清除，其任务和附件仍保留在磁盘上，可以恢复。',
  boardArchived: path => `面板已归档至 ${path}`,
  boardSettingsFor: name => `面板设置 — ${name}`,
  name: '名称',
  boardNamePlaceholder: '面板名称',
  slug: slug => `slug: ${slug}`,
  project: '项目',
  noProject: '无项目（临时沙箱）',
  projectHintPre:
    '新任务将在项目的仓库中运行（每个任务一个 worktree）；每个任务在创建时仍可覆盖其工作区。管理项目请使用 ',
  projectHintCmd: 'nerva project',
  createBoard: '创建面板',
  orchestratorProfile: '编排者配置档',
  defaultAssignee: '默认负责人',
  defaultParen: '（默认）',
  autoDecompose: '自动分解分诊任务',
  profileDescriptions: '配置档说明',
  profileDescriptionsHint: '说明用于引导分解器的路由。可用辅助模型自动生成，或自行填写。',
  profileGoodAt: '这个配置档擅长什么？',
  auto: '自动',
  notify: {
    completedTitle: '任务已完成',
    blockedTitle: '任务受阻 — 需要你的输入',
    blockLoopTitle: '任务已转入分类 — 需要人工决定',
    gaveUpTitle: '任务已停止',
    gaveUpBody: 'Nerva 无法完成这个任务。打开看板查看原因并重新分配。',
    crashedTitle: '任务遇到问题 — Nerva 将自动重试',
    timedOutTitle: '任务耗时过长 — Nerva 将自动重试',
    openKanban: '打开看板',
    artifacts: (n: number) => `${n} 个产物`
  },
  ui: {
    lockedLaneError: '该通道由工作单元流程自动管理。',
    confirmDeleteTask: '确定删除此任务？',
    confirmDeleteSelected: n => `确定删除已选的 ${n} 个任务？`,
    statsAndDiagnostics: '统计与诊断',
    statsAndDiagnosticsRegion: '统计与诊断',
    dismissError: '关闭错误',
    activeWorkers: '活动工作单元',
    loadingActiveWorkers: '正在加载活动工作单元…',
    activeWorkersUnavailable: '活动工作单元不可用。',
    noActiveWorkers: '当前无运行中的工作单元',
    boardStats: '面板统计',
    oldestReadyWait: val => `最早就绪等待: ${val}`,
    none: '无',
    noStatsLoaded: '未加载统计信息',
    diagnosticsCount: n => `诊断 (${n})`,
    diagnosticSeverity: '诊断严重级别',
    allSeverities: '全部级别',
    severityWarningPlus: '警告及以上',
    severityErrorPlus: '错误及以上',
    severityCritical: '严重',
    noActiveDiagnostics: '当前无活动诊断',
    dispatchBusy: '调度器正忙；未加入新请求。',
    dispatchNoItems: '未返回队列项。',
    boardSettings: '面板设置',
    archiveBoard: '归档面板',
    exportBoard: '导出面板',
    importBoard: '导入面板',
    saveBoard: '保存面板',
    saveName: '保存名称',
    exportArchive: '导出归档包',
    importArchive: '导入归档包',
    moreBoardActions: '更多面板操作',
    setActiveBoard: '设为当前活动面板',
    activeServerBoardSet: slug => `服务器活动面板已设为 ${slug}。`,
    archiveConfirm: name => `归档 ${name}？可从已归档面板数据中恢复。`,
    exportOutputPath: '导出输出路径',
    exportOutputPlaceholder: '默认受限归档路径',
    includeAttachments: '包含附件',
    includeWorkerLogs: '包含工作单元日志',
    archivePath: '归档包路径',
    slugOverride: '覆盖标识 (slug)',
    slugOverridePlaceholder: '可选面板标识',
    switchAfterImport: '导入后切换',
    defaultWorkdir: '默认工作目录',
    inheritProjectPath: '继承项目主路径',
    noProjectShort: '无项目',
    boardSettingsNote: '仅在服务器接受更新后，项目和工作目录才会成为此面板的默认工作区。',
    tasksCount: n => `${n} 个任务`,
    searchTasks: '搜索任务',
    orchestration: '编排',
    requestDispatch: '请求调度',
    loadingBoard: '正在加载看板面板…',
    kanbanBoardRegion: '看板面板',
    selectedTasksToolbar: '已选任务',
    moveSelected: '移动所选',
    assignSelected: '分配所选',
    deleteSelected: '删除所选',
    boardWorkspace: dir => `面板工作区: ${dir}`,
    defaultAssigneeFooter: who => `默认负责人: ${who}`,
    autoDecomposeShort: '自动分解',
    registeredProfiles: '已注册配置档',
    registeredProfilesReadonly: '已注册配置档在此为只读，但可分配给任务。',
    unavailable: '不可用',
    titleLabel: '标题',
    workspaceOverrideShort: '工作区覆盖',
    unassignedCap: '未分配',
    parkUnassigned: '搁置未分配',
    skillsShort: '技能',
    parentShort: '父任务',
    modelOverrides: '模型覆盖',
    modelOverrideLabel: '模型覆盖',
    providerOverrideLabel: '提供商覆盖',
    optionalProvider: '可选提供商',
    reasoningEffort: '推理强度',
    inheritCap: '继承',
    goalTurns: '等待您处理之前的轮数和被退回次数',
    goalSection: '评判',
    goalAgreed: '评判已认可',
    goalRefused: '评判要求补充',
    goalUnjudged: '无法评判',
    goalNoVerdict: '尚未提交',
    goalWhatWasDone: '完成的内容',
    goalHandIn: '提交给评判',
    goalAccept: '不经评判直接接受',
    updateWaiting: '上次通知未送达，将再次尝试',
    updateUnknown: '上次通知可能未送达；不会再次发送',
    updateHeld: '订阅此卡片的对话尚未收到通知',
    updateFailed: '对话对上次通知的回应未完成；不会重新运行',
    diagUnavailable: '现在无法执行',
    diagChooseAgent: '选择代理',
    diagCopyFailed: command => `无法复制。命令：${command}`,
    updatesOff: '目前无法发送通知',
    taskDetails: '任务详情',
    closeTask: '关闭任务',
    loadingTask: '正在加载任务…',
    readyUnassignedBanner: '就绪任务尚未分配；将等待可用负责人。',
    decisionNeededBanner: '需要决定 · 自动执行已暂停，等待所有者输入。',
    saveDescription: '保存描述',
    noDescriptionShort: '无描述',
    discussInChat: '在聊天中讨论结果',
    childResults: '子任务结果',
    activitySection: '活动',
    workerHistoryTab: '工作单元历史',
    activityTab: '活动',
    commentsTab: '评论',
    postComment: '发表评论',
    replyAndResume: '回复并恢复',
    whyTaskWaits: '等待原因:',
    refreshTask: '刷新任务',
    reviewCurrentWait: '确认当前等待',
    noRunsRecorded: '暂无运行记录',
    statusLabel: '状态',
    assignProfile: '分配配置档',
    taskPriority: '任务优先级',
    copyPath: '复制路径',
    inheritProfile: '继承配置档',
    loadModelOptions: '加载模型选项',
    addLink: '添加关联',
    notifications: '通知',
    channelLabel: '渠道',
    subscribeChannel: '订阅渠道',
    unsubscribeChannel: '取消订阅渠道',
    taskMetadata: '任务元数据',
    workerControls: '工作单元控制',
    reasonOptional: '原因（可选）',
    recoverInterruptedRun: '检查并恢复中断的运行',
    stopAndReassign: '停止工作进程并重新分配',
    wakeDate: '自动继续',
    parkUntil: '搁置到那时',
    changeDate: '更改日期',
    wakeNow: '立即继续',
    wakesOn: (when: string) => `等待至 ${when}`,
    parkedUntilYou: '已搁置，直到你让它继续。',
    wakeDateNote: '按你的时钟。到时卡片会重新就绪，或等待它依赖的卡片。仍需你批准后才会开始。',
    pauseDispatch: '暂停调度',
    resumeDispatch: '恢复调度',
    boardUnreadable: '无法读取',
    boardPaused: '此面板的调度已暂停。不会提议或启动任何内容，包括你已批准的卡片。可在面板操作中恢复。',
    reassign: '重新分配',
    reviewSection: '审核',
    reviewHandedIn: (who, reviewer) => `由 ${who} 提交` + (reviewer ? ` · 审核人：${reviewer}` : ''),
    reviewWhatWasDone: '给审核人的工作说明',
    reviewSend: '提交审核',
    reviewReviewer: '审核人',
    reviewNobody: '未指定',
    reviewWhatChanges: '需要修改的内容',
    reviewRequestChanges: '要求修改',
    reviewReopen: '不留言直接退回',
    reviewAccept: '接受为完成',
    reviewNote: '智能体只有在你批准后才会审核：由指定的审核人审核；未指定时，由卡片所分配的智能体审核。如果你先在这里决定，就不会再请它审核。',
    reviewStop: '停止工作单元并审核',
    reviewStopWhy: '收回卡片的原因',
    reviewForced: run => `运行 #${run} 已结束，卡片进入审核。工作单元已做的事不会撤销。`,
    reviewSentBack: who => `已退回给 ${who}。只有在你批准后才会重新开始。`,
    reviewAccepted: '已接受。卡片已完成。',
    reviewWaiting: '卡片正在审核中。',
    reviewFolderKept: path => `其文件夹保持不变：${path}`,
    reviewReviewerAtWork: '审核人正在处理此卡片，结论会显示在这里。若要自己决定，请在工作单元历史中终止该运行并解除卡片阻塞。',
    boardOff: '看板已关闭。请在设置中打开“Owner Kanban board tools”(llm.kanban)，然后回到这里。',
    dispatchOff: '智能体尚不能开始卡片。请在设置中打开“Governed Kanban worker dispatch”(llm.kanban_dispatch) 和工具循环 (llm.tool_loop_enabled)。每张卡片仍需你的批准。',
    orchestrationNote: '默认负责人用于你在此页创建的卡片，以及“细化规格”或“分解任务”生成的卡片。编排者会收到被拆分的卡片，以汇总各部分。',
    autoDecomposeNote: (n) => `当工作单元开启时，中枢每轮用本地模型规划最多 ${n} 张最早的分诊卡片：每张变成一张清晰的卡片，或分给合适代理的关联卡片。未经你批准不会开始。退回分诊的卡片等你处理。`,
    planningUsed: (used, daily) => `今天向本地模型发出的规划请求：${used ?? '?'} / ${daily}。`,
    readFirst: '让我先阅读新卡片',
    readFirstNote: '“分解任务”生成的卡片会保持阻塞，直到你解除阻塞。',
    splitInto: (n, held) => `已拆分为 ${n} 张卡片；此卡片等待它们完成。${held ? '请阅读后解除阻塞，让它们开始。' : ''}`,
    writtenOut: held => `这是一项完整的工作，因此已写清楚而未拆分。${held ? '请阅读后解除阻塞，让它开始。' : ''}`,
    swarm: '协作组',
    newSwarm: '新建协作组',
    swarmNote: '工作代理并行工作，核验者检查其结果，之后汇总者才撰写答案。每张卡片开始前都等待你的批准。',
    swarmGoal: '目标',
    swarmWorker: n => `工作代理 ${n}`,
    swarmWorkerTitle: n => `工作代理 ${n} 的任务`,
    swarmAddWorker: '添加工作代理',
    swarmRemoveWorker: n => `移除工作代理 ${n}`,
    swarmVerifier: '核验者（不能是工作代理之一）',
    swarmSynthesizer: '汇总者',
    swarmCreate: '创建协作组',
    swarmState: { open: '进行中', blocked: '等待你处理', done: '完成', stopped: '已停止' },
    swarmStep: { worker: '工作代理', verifier: '核验者', synthesizer: '汇总者' },
    swarmBlackboard: '共享黑板',
    nobody: '无人',
    specify: '细化规格',
    decompose: '分解任务',
    taskLog: '任务日志',
    noDurableLog: '暂无持久化日志记录。',
    attachmentsHeading: '附件',
    actionsHeading: '操作'
  }
}

const zhHant: KanbanMessages = {
  nav: '看板',
  openBoard: '看板：開啟面板',
  newTaskCommand: '看板：新增任務',
  countTip: (running, ready) => `看板 — 執行中 ${running}、就緒 ${ready}`,
  col: {
    triage: { label: '分類', help: '原始想法 — 由細化代理整理出規格。' },
    todo: { label: '待辦', help: '等待相依項目，或未指派。' },
    scheduled: { label: '已排程', help: '等待預定時間到來。' },
    ready: { label: '就緒', help: '相依項目已滿足 — 指派一個設定檔，排程器便會執行它。' },
    running: { label: '執行中', help: '已被工作單元領取 — 有代理在處理。由排程器設定。' },
    blocked: { label: '受阻', help: '工作單元需要人工輸入。' },
    review: { label: '審查', help: '審查代理正在檢查工作。由排程器設定。' },
    done: { label: '完成', help: '已完成；相依它的子任務變為就緒。' },
    archived: { label: '已封存', help: '從預設面板檢視中隱藏。' }
  },
  locked: {
    review: '審查狀態由排程器在審查代理領取卡片時設定。',
    running: '執行中由排程器在工作單元領取卡片時設定。',
    scheduled: '排程需要日期：開啟卡片並在其中擱置。無法拖入。'
  },
  arcRunning: '有代理正在處理它。',
  arcStale: '已領取，但超過 2 分鐘沒有工作單元心跳 — 排程器將重新領取。',
  title: '看板',
  orchestrationSettings: '編排設定',
  newTask: '新增任務',
  filterCards: '篩選卡片…',
  noMatch: '沒有符合篩選條件的任務',
  noTasks: '此面板尚無任務',
  open: '開啟',
  select: modifier => `選取（${modifier}點擊）`,
  deselect: '取消選取',
  moveTo: label => `移至 ${label}`,
  delete: '刪除',
  reviewChecking: '審查代理正在檢查已完成的工作。',
  attachedTip: name => `${name} 已接手 — 排程器將在下一個週期（≤1 分鐘）移交。`,
  orchestratorTip: name => `${name}（編排者）將在下一個週期領取並撰寫規格。`,
  autoAssignTip: name => `將在下一個排程週期自動指派給「${name}」（kanban.default_assignee）。`,
  wontRun: '不會執行',
  wontRunTip: '就緒卡片只有在指派了設定檔後才會執行。開啟卡片設定負責人，或在編排設定中設定預設負責人。',
  noHeartbeat: '無心跳',
  expand: label => `展開 ${label}`,
  collapse: label => `摺疊 ${label}`,
  newTaskIn: label => `在 ${label} 新增任務`,
  empty: '空',
  unassigned: '未指派',
  filters: '篩選',
  allProfiles: '所有設定檔',
  allTenants: '所有租戶',
  showArchived: '顯示已封存',
  groupRunning: '依設定檔分組執行中',
  nSelected: n => `已選取 ${n} 個`,
  moveToShort: '移至',
  assign: '指派',
  unassignAction: '取消指派',
  archive: '封存',
  clearSelection: '清除選取（Esc）',
  refused: '被拒絕',
  bulkFailed: (failed, total, err) => `${total} 個中有 ${failed} 個失敗 — ${err}。失敗的卡片仍保持選取。`,
  titlePlaceholderTriage: '大致想法 — 細化代理會補全',
  titlePlaceholder: '標題',
  descPlaceholder: '描述（選填）',
  priority: '優先順序',
  workspace: '工作區',
  boardDefaultSuffix: '・面板預設',
  workspaceOverride: '工作區路徑（選填覆寫）',
  model: '模型',
  modelInherit: '設定檔預設',
  modelClear: '清除模型覆寫',
  modelHint: '讓此任務使用指定的模型與思考深度。未設定時使用所指派設定檔本身的設定。',
  workspaceInherit: '繼承面板的專案目錄',
  workspaceInheritDir: dir => `留空則繼承 ${dir}`,
  workspaceInheritGeneric: '留空則繼承面板的專案目錄。',
  assignee: '負責人',
  defaultOption: name => `${name}（預設）`,
  parkedOption: '未指派（擱置 — 不會執行）',
  skills: '技能（以逗號分隔）',
  skillsPlaceholder: 'translation, github',
  parent: '父任務（完成前會阻擋）',
  noParent: '— 無父任務 —',
  goalMode: '目標模式（工作單元循環直到評判代理認可完成）',
  creating: '建立中…',
  createTask: '建立任務',
  cancel: '取消',
  save: '儲存',
  estimate: '估算',
  estimateEffort: '估算工作量',
  estimating: '估算中…',
  reEstimate: '重新估算',
  makesModelCall: '會呼叫模型',
  estimateTip: '由輔助模型對 token 數與複雜度的粗略估算 — 會呼叫模型。',
  estimateTipLong: '快速呼叫輔助模型來估算 token 數與複雜度。僅供參考，並非帳單。',
  roughEstimate: '粗略估算',
  tokUnit: 'tok',
  couldNotEstimate: '無法估算',
  complexity: { S: '小', M: '中', L: '大' },
  introBody:
    '卡片不由你執行，而是由代理執行。把有負責人的卡片放入「就緒」，代理會在一分鐘內領取。沒有負責人就不會執行。分類：代理先把想法改寫成合適的任務。待辦：等待其他卡片。已排程：等待計時器。執行中與審查：這是代理的通道，請勿插手。受阻：正在等你。結果會回到卡片上。',
  introGotIt: '知道了',
  evtCreated: (where, assignee) => `已建立${where ? `（${where}）` : ''}${assignee ? `・指派給 ${assignee}` : ''}`,
  evtMovedTo: col => `移至 ${col}`,
  evtParentReopened: parent => `父任務 ${parent} 已重新開啟`,
  evtAssignedTo: assignee => `指派給 ${assignee}`,
  evtUnassigned: '取消指派',
  evtCommentBy: author => `${author} 的留言`,
  evtClaimedReview: '被審查代理領取',
  evtClaimedWorker: '被工作單元領取',
  evtWorkerStarted: '工作單元已啟動',
  evtCompleted: '已完成',
  evtBlocked: '受阻 — 需要人工輸入',
  evtUnblocked: col => `已解除阻擋${col ? ` → ${col}` : ' → 就緒'}`,
  evtReclaimed: '已重新領取 — 已放回佇列',
  evtSpecified: '分類代理已撰寫規格',
  evtPromoted: '相依項目已完成 — 提升為就緒',
  evtScheduled: '已排程稍後執行',
  evtArchived: '已封存',
  evtReprioritized: priority => `優先順序設為 ${priority}`,
  someone: '某人',
  metaPriority: '優先順序',
  metaTenant: '租戶',
  metaCreatedBy: '建立者',
  metaCreated: '建立於',
  metaWorkerPid: '工作單元 PID',
  readyUnassignedTitle: '就緒但未指派 — 這張卡片永遠不會執行。',
  readyUnassignedBody:
    '排程器只領取有負責人的就緒卡片。在上方的負責人欄位選擇一個設定檔（或在編排設定中設定預設負責人），它會在一分鐘內執行。',
  diagnosticsN: n => `診斷・${n}`,
  commandCopied: '指令已複製',
  description: '描述',
  editDescription: '編輯描述',
  cancelEdit: '取消編輯',
  noDescription: '尚無描述。',
  result: '結果',
  latestSummary: '最新摘要',
  noRecordedResult: '未記錄結果',
  dependencies: '相依關係',
  blockedBy: '受阻於',
  blocks: '阻擋',
  comments: n => `留言・${n}`,
  commentsHelpRunning:
    '此任務正在執行。你的備註會在幾秒內融入工作單元目前的回合 — 無需阻擋/解除操作。選擇「附上備註重新排入佇列」則會帶著你的備註從頭重跑任務。',
  commentsHelp: '留言會加入任務討論串。工作單元領取任務時會將其作為脈絡的一部分讀取。',
  send: '傳送',
  comment: '留言',
  messageWorker: '傳訊給執行中的工作單元…',
  addComment: '新增留言…',
  deliveredLive: '幾秒內送達執行中的工作單元。',
  requeueWithNote: '附上備註重新排入佇列',
  notePosted: '備註已發布 — 工作單元已重新排入佇列',
  activity: n => `活動・${n}`,
  runs: n => `執行・${n}`,
  workerLog: '工作單元日誌',
  workerLogTail: '工作單元日誌・末尾',
  attachments: n => `附件・${n}`,
  noAttachments: '尚無附件。',
  uploadAttachment: '上傳附件',
  taskActions: '任務操作',
  copyTaskId: '複製任務 ID',
  copyTitle: '複製標題',
  copiedId: id => `已複製 ${id}`,
  copiedTitle: '已複製標題',
  close: '關閉',
  working: '進行中',
  board: '面板',
  newBoard: '新增面板',
  switchBoard: '切換面板',
  newBoardDots: '新增面板…',
  exportDots: '匯出…',
  importDots: '匯入…',
  renameDots: '重新命名…',
  settingsDots: '設定…',
  exportBoardTitle: '匯出面板…',
  importBoardTitle: '匯入面板…',
  boardExported: path => `面板已匯出至 ${path}`,
  boardImported: name => `已匯入 ${name}`,
  boardImportedAs: slug => `該名稱已被使用，已匯入為 ${slug}`,
  renameBoardTitle: '重新命名面板',
  deleteBoardTitle: name => `確定刪除「${name}」？`,
  deleteBoardConfirm: '面板會被封存而非清除，其任務和附件仍保留在磁碟上，可以還原。',
  boardArchived: path => `面板已封存至 ${path}`,
  boardSettingsFor: name => `面板設定 — ${name}`,
  name: '名稱',
  boardNamePlaceholder: '面板名稱',
  slug: slug => `slug: ${slug}`,
  project: '專案',
  noProject: '無專案（暫存沙箱）',
  projectHintPre:
    '新任務將在專案的儲存庫中執行（每個任務一個 worktree）；每個任務在建立時仍可覆寫其工作區。管理專案請使用 ',
  projectHintCmd: 'nerva project',
  createBoard: '建立面板',
  orchestratorProfile: '編排者設定檔',
  defaultAssignee: '預設負責人',
  defaultParen: '（預設）',
  autoDecompose: '自動分解分類任務',
  profileDescriptions: '設定檔說明',
  profileDescriptionsHint: '說明用於引導分解器的路由。可用輔助模型自動產生，或自行填寫。',
  profileGoodAt: '這個設定檔擅長什麼？',
  auto: '自動',
  notify: {
    completedTitle: '任務已完成',
    blockedTitle: '任務受阻 — 需要你的輸入',
    blockLoopTitle: '任務已轉入分類 — 需要人工決定',
    gaveUpTitle: '任務已停止',
    gaveUpBody: 'Nerva 無法完成這個任務。開啟看板查看原因並重新指派。',
    crashedTitle: '任務遇到問題 — Nerva 將自動重試',
    timedOutTitle: '任務耗時過長 — Nerva 將自動重試',
    openKanban: '開啟看板',
    artifacts: (n: number) => `${n} 個產物`
  },
  ui: {
    lockedLaneError: '該通道由工作單元流程自動管理。',
    confirmDeleteTask: '確定刪除此任務？',
    confirmDeleteSelected: n => `確定刪除已選取的 ${n} 個任務？`,
    statsAndDiagnostics: '統計與診斷',
    statsAndDiagnosticsRegion: '統計與診斷',
    dismissError: '關閉錯誤',
    activeWorkers: '活動工作單元',
    loadingActiveWorkers: '正在載入活動工作單元…',
    activeWorkersUnavailable: '活動工作單元無法使用。',
    noActiveWorkers: '目前無執行中的工作單元',
    boardStats: '面板統計',
    oldestReadyWait: val => `最早就緒等待: ${val}`,
    none: '無',
    noStatsLoaded: '未載入統計資訊',
    diagnosticsCount: n => `診斷 (${n})`,
    diagnosticSeverity: '診斷嚴重等級',
    allSeverities: '全部等級',
    severityWarningPlus: '警告以上',
    severityErrorPlus: '錯誤以上',
    severityCritical: '嚴重',
    noActiveDiagnostics: '目前無活動診斷',
    dispatchBusy: '排程器忙碌中；未加入新請求。',
    dispatchNoItems: '未傳回佇列項目。',
    boardSettings: '面板設定',
    archiveBoard: '封存面板',
    exportBoard: '匯出面板',
    importBoard: '匯入面板',
    saveBoard: '儲存面板',
    saveName: '儲存名稱',
    exportArchive: '匯出封存檔',
    importArchive: '匯入封存檔',
    moreBoardActions: '更多面板操作',
    setActiveBoard: '設為目前活動面板',
    activeServerBoardSet: slug => `伺服器活動面板已設為 ${slug}。`,
    archiveConfirm: name => `封存 ${name}？可從已封存面板資料中還原。`,
    exportOutputPath: '匯出輸出路徑',
    exportOutputPlaceholder: '預設受限封存路徑',
    includeAttachments: '包含附件',
    includeWorkerLogs: '包含工作單元日誌',
    archivePath: '封存檔路徑',
    slugOverride: '覆寫代碼 (slug)',
    slugOverridePlaceholder: '選填面板代碼',
    switchAfterImport: '匯入後切換',
    defaultWorkdir: '預設工作目錄',
    inheritProjectPath: '繼承專案主路徑',
    noProjectShort: '無專案',
    boardSettingsNote: '僅在伺服器接受更新後，專案與工作目錄才會成為此面板的預設工作區。',
    tasksCount: n => `${n} 個任務`,
    searchTasks: '搜尋任務',
    orchestration: '編排',
    requestDispatch: '請求排程',
    loadingBoard: '正在載入看板面板…',
    kanbanBoardRegion: '看板面板',
    selectedTasksToolbar: '已選取任務',
    moveSelected: '移至所選',
    assignSelected: '指派所選',
    deleteSelected: '刪除所選',
    boardWorkspace: dir => `面板工作區: ${dir}`,
    defaultAssigneeFooter: who => `預設負責人: ${who}`,
    autoDecomposeShort: '自動分解',
    registeredProfiles: '已註冊設定檔',
    registeredProfilesReadonly: '已註冊設定檔在此為唯讀，但可指派給任務。',
    unavailable: '無法使用',
    titleLabel: '標題',
    workspaceOverrideShort: '工作區覆寫',
    unassignedCap: '未指派',
    parkUnassigned: '擱置未指派',
    skillsShort: '技能',
    parentShort: '父任務',
    modelOverrides: '模型覆寫',
    modelOverrideLabel: '模型覆寫',
    providerOverrideLabel: '供應商覆寫',
    optionalProvider: '選填供應商',
    reasoningEffort: '推理強度',
    inheritCap: '繼承',
    goalTurns: '等待您處理之前的輪數和被退回次數',
    goalSection: '評判',
    goalAgreed: '評判已認可',
    goalRefused: '評判要求補充',
    goalUnjudged: '無法評判',
    goalNoVerdict: '尚未提交',
    goalWhatWasDone: '完成的內容',
    goalHandIn: '提交給評判',
    goalAccept: '不經評判直接接受',
    updateWaiting: '上次通知未送達，將再次嘗試',
    updateUnknown: '上次通知可能未送達；不會再次傳送',
    updateHeld: '訂閱此卡片的對話尚未收到通知',
    updateFailed: '對話對上次通知的回應未完成；不會重新執行',
    diagUnavailable: '現在無法執行',
    diagChooseAgent: '選擇代理',
    diagCopyFailed: command => `無法複製。命令：${command}`,
    updatesOff: '目前無法傳送通知',
    taskDetails: '任務詳情',
    closeTask: '關閉任務',
    loadingTask: '正在載入任務…',
    readyUnassignedBanner: '就緒任務尚未指派；將等待可用負責人。',
    decisionNeededBanner: '需要決定 · 自動執行已暫停，等待擁有者輸入。',
    saveDescription: '儲存描述',
    noDescriptionShort: '無描述',
    discussInChat: '在聊天中討論結果',
    childResults: '子任務結果',
    activitySection: '活動',
    workerHistoryTab: '工作單元歷史',
    activityTab: '活動',
    commentsTab: '留言',
    postComment: '發布留言',
    replyAndResume: '回覆並繼續',
    whyTaskWaits: '等待原因:',
    refreshTask: '重新整理任務',
    reviewCurrentWait: '確認目前等待',
    noRunsRecorded: '尚無執行記錄',
    statusLabel: '狀態',
    assignProfile: '指派設定檔',
    taskPriority: '任務優先順序',
    copyPath: '複製路徑',
    inheritProfile: '繼承設定檔',
    loadModelOptions: '載入模型選項',
    addLink: '新增關聯',
    notifications: '通知',
    channelLabel: '頻道',
    subscribeChannel: '訂閱頻道',
    unsubscribeChannel: '取消訂閱頻道',
    taskMetadata: '任務中繼資料',
    workerControls: '工作單元控制',
    reasonOptional: '原因（選填）',
    recoverInterruptedRun: '檢查並復原中斷的執行',
    stopAndReassign: '停止工作程序並重新指派',
    wakeDate: '自動繼續',
    parkUntil: '擱置到那時',
    changeDate: '變更日期',
    wakeNow: '立即繼續',
    wakesOn: (when: string) => `等待至 ${when}`,
    parkedUntilYou: '已擱置，直到你讓它繼續。',
    wakeDateNote: '依你的時鐘。到時卡片會重新就緒，或等待它相依的卡片。仍需你核准後才會開始。',
    pauseDispatch: '暫停調度',
    resumeDispatch: '恢復調度',
    boardUnreadable: '無法讀取',
    boardPaused: '此面板的調度已暫停。不會提議或啟動任何內容，包括你已核准的卡片。可在面板操作中恢復。',
    reassign: '重新指派',
    reviewSection: '審核',
    reviewHandedIn: (who, reviewer) => `由 ${who} 提交` + (reviewer ? ` · 審核人：${reviewer}` : ''),
    reviewWhatWasDone: '給審核人的工作說明',
    reviewSend: '提交審核',
    reviewReviewer: '審核人',
    reviewNobody: '未指定',
    reviewWhatChanges: '需要修改的內容',
    reviewRequestChanges: '要求修改',
    reviewReopen: '不留言直接退回',
    reviewAccept: '接受為完成',
    reviewNote: '代理只有在你核准後才會審核：由指定的審核人審核；未指定時，由卡片所指派的代理審核。如果你先在這裡決定，就不會再請它審核。',
    reviewStop: '停止工作單元並審核',
    reviewStopWhy: '收回卡片的原因',
    reviewForced: run => `執行 #${run} 已結束，卡片進入審核。工作單元已做的事不會復原。`,
    reviewSentBack: who => `已退回給 ${who}。只有在你核准後才會重新開始。`,
    reviewAccepted: '已接受。卡片已完成。',
    reviewWaiting: '卡片正在審核中。',
    reviewFolderKept: path => `其資料夾保持不變：${path}`,
    reviewReviewerAtWork: '審核人正在處理此卡片，結論會顯示在這裡。若要自己決定，請在工作單元歷史中終止該執行並解除卡片封鎖。',
    boardOff: '看板已關閉。請在設定中開啟「Owner Kanban board tools」(llm.kanban)，然後回到這裡。',
    dispatchOff: '代理尚無法開始卡片。請在設定中開啟「Governed Kanban worker dispatch」(llm.kanban_dispatch) 和工具迴圈 (llm.tool_loop_enabled)。每張卡片仍需你的核准。',
    orchestrationNote: '預設負責人用於你在此頁建立的卡片，以及「細化規格」或「分解任務」產生的卡片。編排者會收到被拆分的卡片，以彙整各部分。',
    autoDecomposeNote: (n) => `工作單元開啟時，中樞每輪用本機模型規劃最多 ${n} 張最早的分流卡片：每張變成一張清楚的卡片，或分給合適代理的關聯卡片。未經你核准不會開始。退回分流的卡片等你處理。`,
    planningUsed: (used, daily) => `今天向本機模型發出的規劃請求：${used ?? '?'} / ${daily}。`,
    readFirst: '讓我先閱讀新卡片',
    readFirstNote: '「分解任務」產生的卡片會保持封鎖，直到你解除封鎖。',
    splitInto: (n, held) => `已拆分為 ${n} 張卡片；此卡片等待它們完成。${held ? '請閱讀後解除封鎖，讓它們開始。' : ''}`,
    writtenOut: held => `這是一項完整的工作，因此已寫清楚而未拆分。${held ? '請閱讀後解除封鎖，讓它開始。' : ''}`,
    swarm: '協作組',
    newSwarm: '新增協作組',
    swarmNote: '工作代理並行工作，核驗者檢查其結果，之後彙整者才撰寫答案。每張卡片開始前都等待你的核准。',
    swarmGoal: '目標',
    swarmWorker: n => `工作代理 ${n}`,
    swarmWorkerTitle: n => `工作代理 ${n} 的任務`,
    swarmAddWorker: '新增工作代理',
    swarmRemoveWorker: n => `移除工作代理 ${n}`,
    swarmVerifier: '核驗者（不能是工作代理之一）',
    swarmSynthesizer: '彙整者',
    swarmCreate: '建立協作組',
    swarmState: { open: '進行中', blocked: '等待你處理', done: '完成', stopped: '已停止' },
    swarmStep: { worker: '工作代理', verifier: '核驗者', synthesizer: '彙整者' },
    swarmBlackboard: '共享黑板',
    nobody: '無人',
    specify: '細化規格',
    decompose: '分解任務',
    taskLog: '任務日誌',
    noDurableLog: '尚無持久化日誌記錄。',
    attachmentsHeading: '附件',
    actionsHeading: '操作'
  }
}

/** Registered via `ctx.i18n.register` at plugin load (disposer tracked). */
export const KANBAN_LOCALES = defineCatalog<KanbanMessages, 'ro' | 'ja' | 'zh' | 'zh-hant'>({ en, ro, ja, zh, 'zh-hant': zhHant })

// Bind the message SHAPE to a plugin translator: string leaves resolve now,
// function leaves forward their args through t(path, …). One tiny generic
// instead of a hand-written accessor per key.
type Bound<T> = {
  [K in keyof T]: T[K] extends (...args: infer A) => string
    ? (...args: A) => string
    : T[K] extends object
      ? Bound<T[K]>
      : string
}

function bind<T extends object>(t: PluginTranslate, template: T, prefix = ''): Bound<T> {
  const out = {} as Record<string, unknown>

  for (const [key, value] of Object.entries(template)) {
    const path = prefix ? `${prefix}.${key}` : key
    out[key] =
      typeof value === 'function'
        ? (...args: unknown[]) => t(path, ...args)
        : value && typeof value === 'object'
          ? bind(t, value as object, path)
          : t(path)
  }

  return out as Bound<T>
}

export type KanbanText = Bound<KanbanMessages>

/** The kanban strings for the active locale — one hook every component reads. */
export function useKanban(): KanbanText {
  const appearance = useAppearanceContext()
  const rawLocale = appearance?.preferences.lang || (typeof document === 'undefined' ? 'en' : document.documentElement.lang) || 'en'
  const locale = rawLocale.toLowerCase()
  const messages = KANBAN_LOCALES[locale.startsWith('ro')
    ? 'ro'
    : locale.startsWith('ja')
      ? 'ja'
      : locale.startsWith('zh-hant') || locale.startsWith('zh-tw')
        ? 'zh-hant'
        : locale.startsWith('zh')
          ? 'zh'
          : 'en']
  const t: PluginTranslate = (key, ...args) => {
    const value = key.split('.').reduce<unknown>((current, part) => current && typeof current === 'object' ? (current as Record<string, unknown>)[part] : undefined, messages)
    return typeof value === 'function' ? (value as (...a: unknown[]) => string)(...args) : typeof value === 'string' ? value : key
  }
  return useMemo(() => bind(t, en), [locale])
}

// Column labels/help live in i18n; unknown backend statuses fall back to the id.
export const columnLabel = (k: KanbanText, name: string) => k.col[name as keyof KanbanText['col']]?.label ?? name
export const columnHelp = (k: KanbanText, name: string) => k.col[name as keyof KanbanText['col']]?.help ?? ''
export const lockedReason = (k: KanbanText, name: string) => k.locked[name as keyof KanbanText['locked']] ?? ''
