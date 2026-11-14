"""Everyday commands must reach the right tool: if the tool isn't offered, the model says "I can't do that"."""
import pytest

from jarvis.skills import SkillContext, SkillRegistry


class NoEmbed:   # lexical + triggers only: the worst case (the real embedder only adds to this)
    def embed(self, xs):
        return []


@pytest.fixture(scope="module")
def registry():
    return SkillRegistry.discover(SkillContext(config={}, memory=None, router=None), NoEmbed())


COMMANDS = [
 ("open notepad", "open_app"), ("open chrome", "open_app"), ("launch spotify", "open_app"),
 ("open youtube.com", "open_url"), ("go to google.com", "browse_web"),
 ("create a folder called Invoices on my desktop", "create_folder"), ("make a new folder named Church", "create_folder"),
 ("open my documents folder", "list_dir"), ("what's in my downloads folder", "list_dir"),
 ("delete the file old.txt on my desktop", "delete_file"), ("move report.pdf to documents", "move_file"),
 ("find my CV", "search_files"), ("where is my passport scan", "search_files"),
 ("read the file notes.txt", "read_file"), ("write a letter to my landlord and save it", "write_file"),
 ("tidy up my downloads", "organize_folder"), ("what's taking up space on my disk", "find_large_files"),
 ("zip the photos folder", "zip_files"), ("unzip the file I downloaded", "extract_archive"),
 ("summarize this pdf", "summarize_document"), ("download this file https://x.com/a.pdf", "download_file"),
 ("remind me to call mum at 6pm", "set_reminder"), ("remind me tomorrow to pay rent", "set_reminder"),
 ("what reminders do I have", "list_reminders"), ("cancel the reminder about rent", "cancel_reminder"),
 ("add buy milk to my to do list", "add_task"), ("what are my tasks", "list_tasks"), ("I finished the report task", "complete_task"),
 ("what's on my calendar tomorrow", "calendar_events"), ("put a meeting on friday at 3pm", "add_calendar_event"),
 ("when am I free this week", "find_free_time"), ("plan my day", "plan_my_day"),
 ("what's the weather", "weather"), ("will it rain tomorrow in Accra", "weather"),
 ("what's the latest news", "news"), ("search the internet for cheap flights to london", "web_search"),
 ("who is the president of ghana", "web_search"), ("convert 100 dollars to cedis", "currency_convert"),
 ("how much is bitcoin", "crypto_price"), ("apple stock price", "stock_quote"),
 ("what's 15% of 2300", "calculator"), ("convert 5 miles to km", "unit_convert"), ("what time is it in New York", "world_clock"),
 ("how many days until christmas", "date_calc"), ("define serendipity", "dictionary"),
 ("send an email to john about the meeting", "send_email"), ("check my email", "check_email"), ("any new emails", "check_email"),
 ("remember that my wife's birthday is 3 june", "remember"), ("what do you know about me", "list_memories"),
 ("forget my old address", "forget_memory"), ("save John's number 0244123456", "save_contact"), ("what is John's number", "find_contact"),
 ("take a note: buy cement", "add_note"), ("show my notes", "search_notes"),
 ("play music", "play_music"), ("open youtube and play any music", "play_music"), ("play any music you see", "play_music"),
 ("play some gospel songs", "play_music"), ("put on Sarkodie", "play_music"), ("next song", "media_control"),
 ("play my music", "play_my_music"), ("play the songs on my laptop", "play_my_music"),
 ("download any song and play it", "download_free_music"), ("download the song on this page", "browser_download"),
 ("go to a free music website and download a song", "download_free_music"), ("download sarkodie song to the machine", "download_free_music"), ("pause the music", "media_control"), ("turn the volume up", "media_control"),
 ("what's on my screen", "look_at_screen"), ("take a screenshot of my screen", "look_at_screen"),
 ("how much battery do I have", "system_status"), ("why is my laptop slow", "top_processes"), ("close chrome", "close_app"), ("force quit chrome, it is frozen", "kill_process"),
 ("am I connected to the internet", "network_status"), ("copy this to my clipboard", "copy_to_clipboard"),
 ("write a blog post about tithing", "blog_draft_post"), ("publish the draft", "blog_publish"), ("how many drafts are waiting", "blog_draft_count"), ("what is the daily limit for drafts", "blog_queue_status"),
 ("how much have I earned from adsense", "adsense_earnings"), ("share the new post on facebook", "share_blog_post"), ("share the post on my x", "share_blog_post"),
 ("make a video about faith", "make_video"), ("upload the video to youtube", "youtube_upload"),
 ("build me an app for my church", "build_app"), ("find me online jobs", "find_remote_jobs"),
 ("research solar panels overnight", "overnight_job"), ("learn about real estate in ghana", "learn_about"),
 ("I spent 50 cedis on fuel", "log_expense"), ("how much did I spend this month", "expense_report"), ("I got paid 2000", "log_income"),
 ("generate a strong password", "generate_password"), ("make a QR code for my website", "qr_code"),
 ("is this message a scam", "scam_check"), ("run this python code", "run_python"), ("run ipconfig", "run_shell"),
 ("update yourself", "update_yourself"), ("are you working properly", "health_check"), ("why are you slow", "speed_report"),
 ("good morning tony", "daily_briefing"), ("what holidays are coming up", "public_holidays"), ("whose birthday is coming", "upcoming_birthdays"),
 ("get the transcript of this youtube video", "youtube_transcript"), ("tell me about kwame nkrumah from wikipedia", "wikipedia"),
 ("click the login button", "browser_click"), ("what tabs do I have open", "browser_tabs"),
 ("describe this image photo.jpg", "describe_image"), ("write a business proposal for a bakery", "write_proposal"),
 ("go back", "browser_back"), ("switch to offline mode", "set_model_mode"),
]


@pytest.mark.parametrize("command,tool", COMMANDS)
def test_command_reaches_its_tool(registry, command, tool):
    assert tool in registry.skills
    assert tool in [s.name for s in registry.select(command, 6)], command


def test_trigger_patterns_are_real_regexes(registry):
    """A trigger written with doubled backslashes (r"\\\\b...") silently never matches."""
    import re
    for name, s in registry.skills.items():
        for attr in ("triggers", "direct"):
            pat = getattr(s, attr, "")
            if pat:
                re.compile(pat)
                assert "\\\\" not in pat, f"{name}.{attr} has a doubled backslash"
