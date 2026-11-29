// FileJump Backup applet for the COSMIC panel: a status icon that opens the activity popup.
mod app;

fn main() -> cosmic::iced::Result {
    cosmic::applet::run::<app::Applet>(())
}
