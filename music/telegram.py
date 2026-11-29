import os
import re
import requests
import time
from requests.exceptions import RequestException
from django.conf import settings
from django.core.files.base import ContentFile
from django.urls import reverse
from dashboard.utils import normalize_genre
from music.models import TelegramFile
from music.utils import (upload_to_ftp_and_clean, upload_cover_to_ftp, )
from PIL import Image, ImageOps
from pathlib import Path
import unicodedata


def telegram_request_proxies():
    proxy = getattr(settings, "TELEGRAM_PROXY", "").strip()

    if not proxy:
        return None
    return {"http": proxy, "https": proxy, }


def safe_filename(filename):
    name = Path(filename).stem
    ext = Path(filename).suffix.lower()
    name = name.strip()
    name = re.sub(r'[<>:"/\\|?*]', "", name)
    name = unicodedata.normalize("NFKD", name)
    name = re.sub(r"[^\w\s-]", "", name)
    name = re.sub(r"[\s_]+", "-", name)
    name = re.sub(r"-+", "-", name)
    return name.strip("-").lower() + ext


def send_new_music_to_telegram(music):
    print("🚀 send_new_music_to_telegram() CALLED")
    print(f"🎵 Title: {music.title}")

    music_url = f"{settings.SITE_URL}/music/{music.id}/{music.slug_en}/"

    caption = (
        "🎵 <b>آهنگ جدید منتشر شد</b>\n\n"
        f"🎼 {music.title}\n"
        f"🎤 {music.artist.name if music.artist else 'ناشناس'}\n\n"
        f"🔗 <a href='{music_url}'>مشاهده و پخش آهنگ</a>"
    )

    api_base = getattr(settings, "TELEGRAM_API_BASE", "https://api.telegram.org")
    bot_token = settings.TELEGRAM_BOT_TOKEN
    chat_id = settings.TELEGRAM_CHAT_ID
    proxies = telegram_request_proxies()

    has_local_cover = bool(music.cover and getattr(music.cover, "path", None) and os.path.exists(music.cover.path))

    try:
        if has_local_cover:
            print("🖼 Sending local cover file:", music.cover.path)
            url = f"{api_base}/bot{bot_token}/sendPhoto"
            data = {
                "chat_id": chat_id,
                "caption": caption,
                "parse_mode": "HTML",
            }
            with open(music.cover.path, "rb") as photo_file:
                files = {"photo": photo_file}
                response = requests.post(url, data=data, files=files, timeout=30, proxies=proxies)

        elif music.cover_url:
            print("🖼 Fallback to Cover URL:", music.cover_url)
            url = f"{api_base}/bot{bot_token}/sendPhoto"
            data = {
                "chat_id": chat_id,
                "photo": music.cover_url,
                "caption": caption,
                "parse_mode": "HTML",
            }
            response = requests.post(url, data=data, timeout=30, proxies=proxies)

        else:
            print("⚠️ No local cover or cover_url - sending text message")
            url = f"{api_base}/bot{bot_token}/sendMessage"
            data = {
                "chat_id": chat_id,
                "text": caption,
                "parse_mode": "HTML",
                "disable_web_page_preview": False,
            }
            response = requests.post(url, data=data, timeout=30, proxies=proxies)

        print("📤 Telegram Send Status:", response.status_code)
        print("📤 Telegram Send Response:", response.text)

        if response.ok:
            print("✅ Telegram channel post sent successfully.")
        else:
            print("❌ Telegram API returned an error.")

    except Exception as e:
        print("❌ Telegram Send Error:", repr(e))

def process_telegram_audio(audio_data):
    """دریافت فایل صوتی از تلگرام با پروکسی، استخراج اطلاعات، ذخیره در جنگو و آپلود به هاست دانلود"""
    # ایمپورت‌های داخلی برای جلوگیری از تداخل و Circular Import
    from music.models import Music, Album, Artist, Genre, ArtistFollow
    from accounts.models import Notification
    from dashboard.utils import extract_cover, extract_metadata, extract_lyrics
    from music.utils import upload_to_ftp_and_clean  # 👈 اصلاح آدرس ایمپورت به music.utils

    file_id = audio_data.get('file_id')
    if TelegramFile.objects.filter(file_id=file_id).exists():
        print("⛔ این فایل قبلاً وارد سایت شده است.")
        return True
    file_name = audio_data.get('file_name', 'telegram_audio.mp3')

    if not file_name.endswith('.mp3'):
        file_name += '.mp3'

    # 🟢 گرفتن آدرس پروکسی از تنظیمات
    api_base = getattr(settings, 'TELEGRAM_API_BASE', 'https://api.telegram.org')

    try:
        get_file_url = f"{api_base}/bot{settings.TELEGRAM_BOT_TOKEN}/getFile?file_id={file_id}"
        file_info_res = None

        for attempt in range(5):
            try:
                response = requests.get(get_file_url, timeout=15, proxies=telegram_request_proxies())
                file_info_res = response.json()

                if file_info_res.get("ok"):
                    break

            except RequestException as e:
                print(f"🔄 getFile Retry {attempt + 1}/5 : {e}")

            time.sleep(2)

        if not file_info_res or not file_info_res.get("ok"):
            print("❌ getFile Failed")
            return False

        file_path = file_info_res['result']['file_path']
        download_url = f"{api_base}/file/bot{settings.TELEGRAM_BOT_TOKEN}/{file_path}"
        # ۲. دانلود بایت‌های فایل صوتی
        print(f"📥 در حال دانلود آهنگ از تلگرام (پروکسی): {file_name}")
        file_content = None

        for attempt in range(5):
            try:
                r = requests.get(download_url, timeout=45, proxies=telegram_request_proxies())
                file_content = r.content

                if file_content:
                    break

            except RequestException as e:
                print(f"🔄 Download Retry {attempt + 1}/5 : {e}")

            time.sleep(2)

        if not file_content:
            print("❌ Download Failed")
            return False
        # اول موقتاً با اسم اصلی بساز
        mp3_file = ContentFile(file_content, name=file_name)
        # متادیتا را بخوان
        metadata = extract_metadata(mp3_file)
        raw_artist = metadata.get("artist") or audio_data.get("performer") or "Unknown Artist"
        title = metadata.get("title") or audio_data.get("title") or file_name.replace(".mp3", "")

        generated_name = f"{raw_artist} - {title}.mp3"
        safe_name = safe_filename(generated_name)
        mp3_file.name = safe_name
        # ۴. تفکیک خواننده‌ها
        split_pattern = re.compile(
            r'\s+(?:ft\.?|feat\.?|&|/|and|feat.)\s+|[,\u060C]',
            re.IGNORECASE
        )
        artist_names = [name.strip() for name in split_pattern.split(raw_artist) if name.strip()]

        if not artist_names:
            artist_names = ["Unknown Artist"]
        main_artist_name = artist_names[0]
        artist, _ = Artist.objects.get_or_create(name=main_artist_name)

        if len(artist_names) > 1:
            featured_artists_str = ", ".join(artist_names[1:])
            display_title = f"{title} (Ft. {featured_artists_str})"
        else:
            display_title = title

        # ۵. مدیریت ژانر
        genre_name = normalize_genre(metadata.get("genre"))

        if genre_name == "Unknown":
            genre = None
        else:
            genre, _ = Genre.objects.get_or_create(name=genre_name)

        # ۶. مدیریت آلبوم
        album_name = metadata.get("album")
        album = None

        if album_name:
            album_title = album_name.strip()
            # فقط اگر خود تگ آلبوم کلمه Single داشته باشد، آلبوم نساز
            if "single" not in album_title.lower():
                album, created = Album.objects.get_or_create(title=album_title, artist=artist, )

        track_number = None
        if metadata.get("tracknumber"):
            try:
                track_number = int(metadata["tracknumber"].split("/")[0])
            except:
                pass

        year = None
        if metadata.get("date"):
            try:
                year = int(metadata["date"][:4])
            except:
                pass
        lyrics = extract_lyrics(mp3_file)
        # ۷. ذخیره موقت آهنگ در دیتابیس جنگو
        music = Music.objects.create(title=display_title, artist=artist, genre=genre, album=album, file=mp3_file,
                                     track_number=track_number, year=year, lyrics=lyrics,
                                     search_aliases="")
        # ۸. متصل کردن ManyToMany آرتیست‌ها
        for name in artist_names:
            art_obj, _ = Artist.objects.get_or_create(name=name.strip())
            music.artists.add(art_obj)

        # ۹. ارسال نوتیفیکیشن برای فالورها
        followers = ArtistFollow.objects.filter(artist=artist)
        notifications = []
        for follow in followers:
            notifications.append(
                Notification(
                    user=follow.user,
                    title='آهنگ جدید',
                    message=f'{artist.name} آهنگ جدید "{music.title}" را منتشر کرد.',
                    url=reverse("music_detail", kwargs={"pk": music.id, "slug_en": music.slug_en, })))

        Notification.objects.bulk_create(notifications)
        # ۱۰. استخراج و ذخیره کاور
        cover = extract_cover(mp3_file)

        if cover:
            # بررسی اینکه آیا این آلبوم قبلاً کاور دارد یا خیر
            existing_cover_path = None
            if album and album.cover:
                # اگر آلبوم کاور محلی دارد، مسیر فایل آن را بردار
                if album.cover.name and os.path.exists(album.cover.path):
                    existing_cover_path = album.cover.path

            if existing_cover_path:
                # 🟢 اگر آلبوم از قبل کاور دارد، از همان فایل قبلی استفاده کن و فایل جدیدی نساز!
                music.cover = album.cover
                music.cover_url = album.cover_url
                music.save(update_fields=["cover", "cover_url"])
                print(f"♻️ استفاده از کاور تکرارشده‌ی آلبوم برای آهنگ: {music.title}")
            else:
                # 🔵 اگر اولین بار است یا آلبوم ندارد، کاور را پردازش و ذخیره کن
                music.cover.save(cover.name, cover, save=True)
                local_cover = music.cover.path

                # ---------- Crop + Compress ----------
                image = Image.open(local_cover).convert("RGB")
                image = ImageOps.fit(image, (400, 400), Image.Resampling.LANCZOS)
                image.save(local_cover, "JPEG", quality=85, optimize=True)

                # ---------- Upload FTP ----------
                cover_url = upload_cover_to_ftp(local_cover)

                if cover_url:
                    music.cover_url = cover_url
                    music.save(update_fields=["cover_url"])

                    # اگر آهنگ متعلق به آلبوم است، کاور را روی خود آلبوم هم تنظیم کن
                    if album:
                        album.cover = music.cover
                        album.cover_url = cover_url
                        album.save(update_fields=["cover", "cover_url"])

            # ---------- حذف فایل از دیسک لیارا ----------
            # if os.path.exists(local_cover):
            #     os.remove(local_cover)
            #
            # if music.cover:
            #     music.cover.delete(save=False)
            # if album and album.cover:
            #     album.cover.delete(save=False)

        # ۱۱. ثبت شناسه فایل تلگرام
        TelegramFile.objects.create(file_id=file_id, music=music)

        # ۱۲. انتقال فایل mp3 به هاست دانلود
        if music.file and os.path.exists(music.file.path):
            local_file_path = music.file.path
            if not os.path.exists(local_file_path):
                raise Exception("Local MP3 Missing")

            print(f"🚀 شروع انتقال فایل تلگرامی با شناسه {music.id} به هاست دانلود...")

            success = upload_to_ftp_and_clean(instance_id=music.id, local_file_path=local_file_path,
                                              remote_dir="public_html/tracks", )

            if not success:
                raise Exception("Upload MP3 failed")

            print(f"✅ آهنگ '{display_title}' با موفقیت پردازش و به هاست دانلود منتقل شد.")

            # 📤 ارسال به کانال تلگرام
            try:
                send_new_music_to_telegram(music)
                print("✅ ارسال به کانال تلگرام انجام شد.")
            except Exception as e:
                print("❌ خطا در ارسال به کانال تلگرام:", repr(e))

            return True

    except Exception as e:
        print("❌ خطا در فرآیند پردازش و ذخیره فایل تلگرام:", e)
        return False
