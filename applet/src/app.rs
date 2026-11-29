//! The applet: a panel icon showing the backup's state, and a popup with what it's doing.
//!
//! Everything it shows comes from `filejump watch`, which prints the status as one JSON line every
//! couple of seconds (the same reading the panel icon and Activity window use). Buttons run the
//! `filejump` command, so the applet itself holds no backup logic.

use std::path::PathBuf;
use std::process::Stdio;
use std::time::Duration;

use cosmic::iced::futures::{self, SinkExt};
use cosmic::iced::platform_specific::shell::wayland::commands::popup::{destroy_popup, get_popup};
use cosmic::iced::{Alignment, Length, Limits, Subscription, window::Id};
use cosmic::prelude::*;
use cosmic::widget;
use serde::Deserialize;
use tokio::io::{AsyncBufReadExt, BufReader};

#[derive(Debug, Clone, Default, Deserialize)]
pub struct Progress {
    fraction: Option<f32>,
    detail: String,
    note: String,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct Item {
    name: String,
    folder: String,
    fraction: f32,
    detail: String,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct Job {
    id: String,
    label: String,
    state: String,
    running: bool,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct Finished {
    label: String,
    detail: String,
    failed: bool,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct Recent {
    name: String,
    folder: String,
    detail: String,
    error: bool,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct Status {
    icon: String,
    status: String,
    last: String,
    paused: bool,
    progress: Option<Progress>,
    uploading: Vec<Item>,
    queue: Vec<Job>,
    recent: Vec<Recent>,
    log: String,
    home: String,
    #[serde(default)]
    finished: Vec<Finished>,
    /// Height of each screen in logical pixels, by output name.
    #[serde(default)]
    screens: std::collections::HashMap<String, f32>,
}

#[derive(Default)]
pub struct Applet {
    core: cosmic::Core,
    popup: Option<Id>,
    /// Whether the open popup is the right-click menu (else the activity popup).
    menu: bool,
    status: Option<Status>,
    problem: Option<String>,
    /// The panel icon: the state's one-colour (-symbolic) icon, as the panel draws icons as silhouettes.
    panel_icon: String,
}

#[derive(Debug, Clone)]
pub enum Message {
    TogglePopup,
    /// Right-click: the menu the tray icon used to have.
    ToggleMenu,
    /// Open the Activity window.
    Activity,
    PopupClosed(Id),
    Status(Box<Status>),
    Problem(String),
    /// Run `filejump` with these arguments.
    Run(Vec<String>),
    /// Open the Settings window.
    Settings,
    /// Open a file (e.g. the backup log) with its default app.
    Open(String),
}

/// A program installed next to this applet (e.g. ~/.local/bin/filejump), else found on PATH.
fn sibling(name: &str) -> PathBuf {
    std::env::current_exe()
        .ok()
        .and_then(|exe| exe.parent().map(|dir| dir.join(name)))
        .filter(|path| path.exists())
        .unwrap_or_else(|| PathBuf::from(name))
}

fn spawn(program: PathBuf, args: &[String]) {
    let _ = std::process::Command::new(program)
        .args(args)
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn();
}

/// Runs `filejump watch` for as long as the applet lives, restarting it if it stops.
fn status_feed() -> impl futures::Stream<Item = Message> {
    cosmic::iced::stream::channel(8, |mut out: futures::channel::mpsc::Sender<Message>| async move {
        loop {
            let child = tokio::process::Command::new(sibling("filejump"))
                .arg("watch")
                .stdin(Stdio::null())
                .stdout(Stdio::piped())
                .stderr(Stdio::null())
                .kill_on_drop(true)
                .spawn();
            match child {
                Ok(mut child) => {
                    if let Some(stdout) = child.stdout.take() {
                        let mut lines = BufReader::new(stdout).lines();
                        while let Ok(Some(line)) = lines.next_line().await {
                            let message = match serde_json::from_str::<Status>(&line) {
                                Ok(status) => Message::Status(Box::new(status)),
                                Err(err) => Message::Problem(format!("Unexpected status: {err}")),
                            };
                            let _ = out.send(message).await;
                        }
                    }
                    let _ = child.wait().await;
                    let _ = out.send(Message::Problem("The status feed stopped; restarting…".into())).await;
                }
                Err(err) => {
                    let _ = out.send(Message::Problem(format!("Couldn't run filejump: {err}"))).await;
                }
            }
            tokio::time::sleep(Duration::from_secs(5)).await;
        }
    })
}

/// Height the buttons row at the bottom of the popup needs.
const BUTTONS_HEIGHT: f32 = 64.0;

impl Applet {
    /// The popup may use up to half of the height of the screen this applet is on.
    fn max_popup_height(&self) -> f32 {
        self.status
            .as_ref()
            .and_then(|st| st.screens.get(&self.core.applet.output_name))
            .map_or(540.0, |height| (height / 2.0).max(300.0))
    }

    fn heading(text: &str) -> Element<'_, Message> {
        widget::text::heading(text).into()
    }

    fn file_row<'a>(name: &'a str, folder: &'a str, below: Vec<Element<'a, Message>>) -> Element<'a, Message> {
        let mut col = widget::Column::new()
            .spacing(2)
            .push(widget::text::body(name))
            .push(widget::text::caption(format!("In {folder}")));
        for element in below {
            col = col.push(element);
        }
        col.into()
    }

    fn popup_content(&self) -> Element<'_, Message> {
        let Some(st) = &self.status else {
            let text = self.problem.clone().unwrap_or_else(|| "Starting…".into());
            return widget::Column::new().padding(16).push(widget::text::body(text)).into();
        };

        let mut col = widget::Column::new().spacing(10).padding(16).width(Length::Fill);

        // Status line.
        col = col.push(
            widget::Row::new()
                .spacing(12)
                .align_y(Alignment::Center)
                .push(widget::icon::from_name(st.icon.as_str()).size(40))
                .push(
                    widget::Column::new()
                        .spacing(2)
                        .push(widget::text::title4(st.status.as_str()).width(Length::Fill))
                        .push(widget::text::caption(st.last.as_str())),
                ),
        );

        // Overall progress.
        if let Some(progress) = &st.progress {
            col = col.push(widget::progress_bar::determinate_linear(progress.fraction.unwrap_or(0.0)).girth(6).width(Length::Fill));
            col = col.push(widget::text::body(progress.detail.as_str()));
            if !progress.note.is_empty() {
                col = col.push(widget::text::caption(progress.note.as_str()));
            }
        }

        // Each file uploading now.
        if !st.uploading.is_empty() {
            col = col.push(Self::heading("Uploading now"));
            for item in st.uploading.iter().take(6) {
                col = col.push(Self::file_row(
                    &item.name,
                    &item.folder,
                    vec![
                        widget::progress_bar::determinate_linear(item.fraction).girth(4).width(Length::Fill).into(),
                        widget::text::caption(item.detail.as_str()).into(),
                    ],
                ));
            }
            if st.uploading.len() > 6 {
                col = col.push(widget::text::caption(format!("…and {} more", st.uploading.len() - 6)));
            }
        }

        // Queued right-click actions, with Cancel on the waiting ones.
        if !st.queue.is_empty() {
            col = col.push(Self::heading("Queue"));
            for job in &st.queue {
                let mut row = widget::Row::new().spacing(8).align_y(Alignment::Center).push(
                    widget::Column::new()
                        .spacing(2)
                        .width(Length::Fill)
                        .push(widget::text::body(job.label.as_str()))
                        .push(widget::text::caption(job.state.as_str())),
                );
                row = row.push(
                    widget::button::standard(if job.running { "Stop" } else { "Cancel" })
                        .on_press(Message::Run(vec!["cancel".into(), job.id.clone()])),
                );
                col = col.push(row);
            }
        }

        // Recently finished jobs (yours, and automatic ones that failed).
        if !st.finished.is_empty() {
            col = col.push(Self::heading("Recently finished"));
            for f in &st.finished {
                let detail = if f.failed {
                    widget::text::caption(format!("⚠ {}", f.detail))
                } else {
                    widget::text::caption(f.detail.as_str())
                };
                col = col.push(
                    widget::Column::new().spacing(2).push(widget::text::body(f.label.as_str())).push(detail),
                );
            }
        }

        // Recently synced.
        if !st.recent.is_empty() {
            col = col.push(Self::heading("Recently synced"));
            for r in &st.recent {
                let detail = if r.error {
                    widget::text::caption(format!("⚠ {}", r.detail))
                } else {
                    widget::text::caption(r.detail.as_str())
                };
                col = col.push(Self::file_row(&r.name, &r.folder, vec![detail.into()]));
            }
        }

        // Actions.
        let pause = if st.paused {
            widget::button::standard("Resume").on_press(Message::Run(vec!["resume".into()]))
        } else {
            widget::button::standard("Pause 2 h").on_press(Message::Run(vec!["pause".into(), "2".into()]))
        };
        let mut buttons = widget::Row::new()
            .spacing(8)
            .push(widget::button::suggested("Sync now").on_press(Message::Run(vec!["sync-now".into()])))
            .push(pause)
            .push(widget::Space::new().width(Length::Fill))
            .push(widget::button::standard("Settings").on_press(Message::Settings));
        if !st.log.is_empty() {
            buttons = buttons.push(widget::button::text("Log").on_press(Message::Open(st.log.clone())));
        }

        // The list scrolls; the buttons stay at the bottom, and the whole popup stays within half the screen.
        widget::Column::new()
            .push(
                widget::container(widget::scrollable(col).height(Length::Shrink))
                    .max_height(self.max_popup_height() - BUTTONS_HEIGHT),
            )
            .push(widget::divider::horizontal::default())
            .push(widget::container(buttons).padding(12))
            .into()
    }
}

impl Applet {
    /// The right-click menu: the same actions the tray icon's menu had.
    fn menu_content(&self) -> Element<'_, Message> {
        let item = |label: &str, message: Message| {
            cosmic::applet::menu_button(widget::text::body(label.to_string())).on_press(message)
        };
        let divider = || cosmic::applet::padded_control(widget::divider::horizontal::default());
        let mut col = widget::Column::new().padding([8, 0]);
        if let Some(st) = &self.status {
            col = col
                .push(cosmic::applet::padded_control(
                    widget::Column::new()
                        .spacing(2)
                        .push(widget::text::body(st.status.as_str()))
                        .push(widget::text::caption(st.last.as_str())),
                ))
                .push(divider());
        }
        col = col
            .push(item("Show activity…", Message::Activity))
            .push(item("Sync now", Message::Run(vec!["sync-now".into()])));
        if self.status.as_ref().is_some_and(|s| s.paused) {
            col = col.push(item("Resume syncing", Message::Run(vec!["resume".into()])));
        } else {
            for hours in ["2", "8", "24"] {
                col = col.push(item(
                    &format!("Pause syncing for {hours} hours"),
                    Message::Run(vec!["pause".into(), hours.into()]),
                ));
            }
        }
        col = col.push(divider());
        if let Some(st) = &self.status {
            col = col.push(item("Open my files", Message::Open(st.home.clone())));
            if !st.log.is_empty() {
                col = col.push(item("View backup log", Message::Open(st.log.clone())));
            }
        }
        col.push(item("Settings…", Message::Settings)).into()
    }

    /// Opens the popup (activity, or the right-click menu), or closes it if that one is already open.
    fn toggle(&mut self, menu: bool) -> Task<cosmic::Action<Message>> {
        let mut tasks = Vec::new();
        if let Some(open) = self.popup.take() {
            tasks.push(destroy_popup(open));
            if self.menu == menu {
                return Task::batch(tasks); // clicking again closes it
            }
        }
        let id = Id::unique();
        self.popup = Some(id);
        self.menu = menu;
        let mut settings =
            self.core.applet.get_popup_settings(self.core.main_window_id().unwrap(), id, None, None, None);
        settings.positioner.size_limits = if menu {
            Limits::NONE.min_width(240.0).max_width(320.0).min_height(60.0).max_height(600.0)
        } else {
            Limits::NONE.min_width(360.0).max_width(440.0).min_height(120.0).max_height(self.max_popup_height())
        };
        tasks.push(get_popup(settings));
        Task::batch(tasks)
    }
}

impl cosmic::Application for Applet {
    type Executor = cosmic::executor::Default;
    type Flags = ();
    type Message = Message;
    const APP_ID: &'static str = "dev.filejump.BackupApplet";

    fn core(&self) -> &cosmic::Core {
        &self.core
    }

    fn core_mut(&mut self) -> &mut cosmic::Core {
        &mut self.core
    }

    fn init(core: cosmic::Core, _flags: ()) -> (Self, Task<cosmic::Action<Message>>) {
        let panel_icon = "filejump-tray-ok-symbolic".to_string();
        (Applet { core, panel_icon, ..Default::default() }, Task::none())
    }

    fn on_close_requested(&self, id: Id) -> Option<Message> {
        Some(Message::PopupClosed(id))
    }

    /// The icon in the panel.
    fn view(&self) -> Element<'_, Message> {
        widget::mouse_area(self.core.applet.icon_button(&self.panel_icon).on_press(Message::TogglePopup))
            .on_right_press(Message::ToggleMenu)
            .into()
    }

    /// The popup: activity on a click, the menu on a right-click.
    fn view_window(&self, _id: Id) -> Element<'_, Message> {
        let content = if self.menu { self.menu_content() } else { self.popup_content() };
        self.core.applet.popup_container(content).into()
    }

    fn subscription(&self) -> Subscription<Message> {
        Subscription::run(status_feed)
    }

    fn update(&mut self, message: Message) -> Task<cosmic::Action<Message>> {
        // Choosing something in the right-click menu closes it.
        let close_menu = self.menu
            && matches!(message, Message::Run(_) | Message::Settings | Message::Open(_) | Message::Activity);
        let after = if close_menu {
            self.popup.take().map(destroy_popup).unwrap_or_else(Task::none)
        } else {
            Task::none()
        };
        match message {
            Message::Status(status) => {
                self.panel_icon = format!("{}-symbolic", status.icon);
                self.status = Some(*status);
                self.problem = None;
            }
            Message::Problem(text) => self.problem = Some(text),
            Message::Run(args) => spawn(sibling("filejump"), &args),
            Message::Settings => spawn(sibling("filejump-tray"), &["--settings".into()]),
            Message::Open(path) => spawn(PathBuf::from("xdg-open"), &[path]),
            Message::Activity => spawn(sibling("filejump-tray"), &["--activity".into()]),
            Message::TogglePopup => return self.toggle(false),
            Message::ToggleMenu => return self.toggle(true),
            Message::PopupClosed(id) => {
                if self.popup == Some(id) {
                    self.popup = None;
                }
            }
        }
        after
    }

    fn style(&self) -> Option<cosmic::iced::theme::Style> {
        Some(cosmic::applet::style())
    }
}
