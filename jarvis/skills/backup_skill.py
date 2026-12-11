"""'Back up your memory to the cloud / copy your memory folder to OneDrive': backup_memory."""
from __future__ import annotations

from .base import Skill, SkillError, report


class BackupMemory(Skill):
    name = "backup_memory"
    description = ("COPY your memory and settings (your ~/.jarvis folder: memory, conversations, facts, reminders, blog "
                   "records, settings, Telegram pairing, the skills you wrote) into one dated .zip in the cloud "
                   "(OneDrive / Google Drive / Dropbox / iCloud Drive folder on this computer: their app uploads it) or any folder "
                   "they name (a USB stick, Documents). Safe while you run; nothing in ~/.jarvis is moved or changed. "
                   "API keys are left out unless they ask for them (include_keys). action='where' lists the cloud "
                   "folders found. Use for 'back up your memory', 'copy your memory folder to the cloud', 'save a "
                   "backup of yourself'.")
    keywords = ("backup back up copy memory memories jarvis folder data cloud onedrive google drive dropbox usb save "
                "safe keep a copy of yourself restore")
    triggers = (r"\b(back ?up|backups?|copy|copies|save|upload|sync|put|keep)\b.{0,50}\b(your|my|tony'?s?|the|his)\s+"
                r"(memory|memories|brain|data|data folder|settings|\.?jarvis( folder)?|memory folder)\b"
                r"|\b(memory|\.jarvis|data) folder\b.{0,50}\b(cloud|onedrive|one drive|google drive|dropbox|usb|backup)\b"
                r"|\bback ?up\b.{0,30}\b(yourself|everything you (know|remember))\b")
    parameters = {"type": "object", "properties": {
        "action": {"type": "string", "enum": ["backup", "where"], "default": "backup"},
        "destination": {"type": "string", "description": "'onedrive', 'google drive', 'dropbox', 'cloud' (the first "
                                                         "cloud folder found), or a folder path (e.g. 'E:\\\\'). "
                                                         "Empty = the cloud if there is one, else Documents"},
        "include_keys": {"type": "boolean", "default": False,
                         "description": "also copy the API keys and Google sign-in: ONLY when they ask for keys"}}}

    def is_risky(self, args: dict) -> bool:
        return bool(args.get("include_keys"))            # keys leaving the computer: they confirm first

    def describe_call(self, args: dict) -> str:
        if args.get("action") == "where":
            return "list the cloud folders on this computer"
        try:
            from jarvis import backup
            name, folder, _ = backup.destination(args.get("destination") or "")
            where = f"{name} ({folder})"
        except Exception:
            where = args.get("destination") or "the cloud"
        return (f"copy your memory and settings into a .zip in {where}"
                + (", INCLUDING your API keys and Google sign-in" if args.get("include_keys") else ""))

    def run(self, action: str = "backup", destination: str = "", include_keys: bool = False) -> str:
        from jarvis import backup
        if action == "where":
            clouds = backup.cloud_folders()
            return backup._have(clouds) + f" Your memory itself is in {backup.data_dir()}."
        try:
            name, folder, cloud = backup.destination(destination)
            db = (self.ctx.config or {}).get("memory", {}).get("db_path")
            from jarvis.config import expand
            res = backup.make(folder, include_keys=include_keys, db=expand(db) if db else None)
        except ValueError as e:
            raise SkillError(f"{e}. Tell the user exactly this.") from e
        except OSError as e:
            raise SkillError(f"couldn't write the backup into {destination or 'that folder'}: {e}. Tell the user "
                             "exactly this.") from e
        where = (f"in {name}, so it's going up to the cloud by itself ({res['path']})" if cloud
                 else f"in {res['path']} (on this computer, NOT in the cloud: there's no cloud folder here"
                      + (")" if name == "Documents" else "; that's the folder they named)"))
        out = [f"Backed up my memory: {res['files']} file(s), {backup.human(res['size'])}, {where}. Nothing in my "
               "memory folder was moved or changed."]
        if res["left_out"]:
            out.append("Left out: " + "; ".join(res["left_out"]) + ".")
        out.append("To restore it, close me and unzip it into your user folder (RESTORE.txt inside says how).")
        return report(" ".join(out) + " (Tell the user exactly this.)")
