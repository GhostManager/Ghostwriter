from io import BytesIO
from tempfile import TemporaryDirectory

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from PIL import Image

from ghostwriter.factories import AdminFactory
from ghostwriter.home.models import UserProfile


class UserAdminTests(TestCase):
    def setUp(self):
        self.client.force_login(AdminFactory())
        self.add_url = reverse("admin:users_user_add")
        self.user_data = {
            "username": "new-admin-managed-user",
            "password1": "Example-user-password!42",
            "password2": "Example-user-password!42",
        }

    def test_add_form_offers_optional_avatar(self):
        response = self.client.get(self.add_url)
        self.assertContains(response, 'enctype="multipart/form-data"')
        self.assertContains(response, 'name="avatar"')
        self.assertNotContains(response, 'name="userprofile-0-avatar"')

        response = self.client.post(self.add_url, self.user_data)
        self.assertEqual(response.status_code, 302)
        profile = UserProfile.objects.get(user__username=self.user_data["username"])
        self.assertFalse(profile.avatar)

    def test_add_user_saves_avatar_to_existing_profile(self):
        image = BytesIO()
        Image.new("RGB", (1, 1)).save(image, format="PNG")
        avatar = SimpleUploadedFile("avatar.png", image.getvalue(), content_type="image/png")

        with TemporaryDirectory() as media_root, self.settings(MEDIA_ROOT=media_root):
            response = self.client.post(self.add_url, {**self.user_data, "avatar": avatar, "_continue": "1"})
            self.assertEqual(response.status_code, 302)
            profile = UserProfile.objects.get(user__username=self.user_data["username"])
            self.assertEqual(profile.avatar.name, f"images/user_avatars/{profile.user_id}/avatar.png")
            with profile.avatar.open("rb") as saved_avatar:
                self.assertEqual(saved_avatar.read(), image.getvalue())

            change_url = reverse("admin:users_user_change", args=[profile.user_id])
            self.assertRedirects(response, change_url, fetch_redirect_response=False)
            change_page = self.client.get(change_url)
            avatar_url = reverse("users:avatar_download", args=[self.user_data["username"]]) + "?view=true"
            self.assertContains(change_page, f'href="{avatar_url}"')
            self.assertContains(change_page, 'name="userprofile-0-avatar"')
            self.assertContains(change_page, 'name="userprofile-0-avatar-clear"')

            avatar_response = self.client.get(avatar_url)
            self.assertEqual(avatar_response.status_code, 200)
            self.assertEqual(b"".join(avatar_response.streaming_content), image.getvalue())

    def test_invalid_avatar_prevents_user_creation(self):
        response = self.client.post(
            self.add_url,
            {**self.user_data, "avatar": SimpleUploadedFile("avatar.png", b"invalid", content_type="image/png")},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["adminform"].form.errors.as_data()["avatar"][0].code, "invalid_image")
        self.assertFalse(get_user_model().objects.filter(username=self.user_data["username"]).exists())
