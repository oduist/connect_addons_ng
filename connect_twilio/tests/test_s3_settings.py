# -*- coding: utf-8 -*-
import json

from odoo.tests import tagged
from odoo.tests.common import TransactionCase


@tagged("post_install", "-at_install")
class TestS3Settings(TransactionCase):

    def _settings(self):
        settings = self.env["connect.settings"].sudo().search([], limit=1)
        if not settings:
            settings = self.env["connect.settings"].sudo().with_context(
                no_constrains=True
            ).create({})
        return settings

    def test_bucket_name_gets_default_prefix(self):
        settings = self._settings()
        settings.write({"aws_s3_bucket": "recordings-acme"})
        self.assertEqual(
            settings.aws_s3_bucket_name, "oduist-connect-recordings-acme"
        )

    def test_bucket_name_honours_custom_prefix(self):
        settings = self._settings()
        settings.write({
            "aws_s3_bucket_prefix": "my-prefix-",
            "aws_s3_bucket": "acme",
        })
        self.assertEqual(settings.aws_s3_bucket_name, "my-prefix-acme")

    def test_s3_url_compute_uses_full_bucket_name(self):
        settings = self._settings()
        settings.write({
            "aws_s3_bucket": "my-bucket",
            "aws_region": "eu-central-1",
            "aws_s3_prefix": "recordings",
        })
        # The prefix is applied before the URL is built — the URL must carry
        # the FULL bucket name, not what the admin typed.
        self.assertEqual(
            settings.aws_s3_url,
            "https://oduist-connect-my-bucket.s3.eu-central-1.amazonaws.com/recordings",
        )

    def test_s3_url_empty_without_bucket(self):
        settings = self._settings()
        settings.write({"aws_s3_bucket": False, "aws_region": "us-east-1"})
        self.assertFalse(settings.aws_s3_url)

    def test_iam_policy_tracks_bucket_prefix(self):
        settings = self._settings()
        settings.write({"aws_s3_bucket_prefix": "my-prefix-"})
        doc = json.loads(settings.aws_iam_policy)
        create = next(
            s for s in doc["Statement"] if s["Sid"] == "CreateAndConfigureBucket"
        )
        self.assertEqual(create["Resource"], "arn:aws:s3:::my-prefix-*")

    def test_secret_is_stored_and_masked(self):
        settings = self._settings()
        settings.write({"display_aws_secret_access_key": "SECRETVALUE"})
        self.assertEqual(settings.aws_secret_access_key, "SECRETVALUE")
        self.assertEqual(
            settings.display_aws_secret_access_key, "****"
        )

    def test_unrelated_write_keeps_the_stored_secret(self):
        settings = self._settings()
        settings.write({"display_aws_secret_access_key": "SECRETVALUE"})
        # A later write that does not mention the secret must not clobber it
        # with the masked display value.
        settings.write({"aws_s3_prefix": "recordings"})
        self.assertEqual(settings.aws_secret_access_key, "SECRETVALUE")
        self.assertEqual(
            settings.display_aws_secret_access_key, "****"
        )

    # ---- provisioning guards ----

    def test_provision_requires_bucket(self):
        from odoo.exceptions import ValidationError
        settings = self._settings()
        settings.write({"aws_s3_bucket": False, "aws_region": "eu-central-1"})
        with self.assertRaises(ValidationError):
            settings.action_provision_s3_bucket()

    def test_create_twilio_credential_requires_aws_keys(self):
        from odoo.exceptions import ValidationError
        settings = self._settings()
        settings.write({
            "aws_access_key_id": False,
            "display_aws_secret_access_key": False,
        })
        settings.with_context(skip_protected_fields=True).sudo().write(
            {"aws_secret_access_key": False}
        )
        settings.write({"s3_recordings_enabled": True, "twilio_manage_aws_credentials": True})
        with self.assertRaisesRegex(ValidationError, "access key"):
            settings.action_create_twilio_aws_credential()

    def test_recreate_twilio_credential_requires_aws_keys(self):
        from odoo.exceptions import ValidationError
        settings = self._settings()
        settings.write({"aws_access_key_id": False})
        settings.with_context(skip_protected_fields=True).sudo().write(
            {"aws_secret_access_key": False}
        )
        settings.write({"s3_recordings_enabled": True, "twilio_manage_aws_credentials": True})
        with self.assertRaisesRegex(ValidationError, "access key"):
            settings.action_recreate_twilio_aws_credential()

    def test_provision_rejects_a_bucket_of_another_account(self):
        from unittest.mock import patch
        from odoo.exceptions import ValidationError
        try:
            from botocore.exceptions import ClientError
        except ImportError:
            self.skipTest('boto3 is optional')
        settings = self._settings()
        settings.write({'aws_s3_bucket': 'taken', 'aws_region': 'eu-west-1'})
        with patch.object(type(settings), '_get_s3_client') as get_client:
            client = get_client.return_value
            client.create_bucket.side_effect = ClientError(
                {'Error': {'Code': 'BucketAlreadyExists', 'Message': 'taken'}}, 'CreateBucket')
            with self.assertRaisesRegex(ValidationError, 'another AWS account'):
                settings.action_provision_s3_bucket()
            client.put_public_access_block.assert_not_called()

    def test_provision_explains_a_rejected_configuration(self):
        from unittest.mock import patch
        from odoo.exceptions import ValidationError
        try:
            from botocore.exceptions import ClientError
        except ImportError:
            self.skipTest('boto3 is optional')
        settings = self._settings()
        settings.write({'aws_s3_bucket': 'partial', 'aws_region': 'eu-west-1'})
        with patch.object(type(settings), '_get_s3_client') as get_client:
            client = get_client.return_value
            client.put_bucket_encryption.side_effect = ClientError(
                {'Error': {'Code': 'AccessDenied', 'Message': 'denied'}}, 'PutBucketEncryption')
            with self.assertRaisesRegex(ValidationError, 'rejected its configuration'):
                settings.action_provision_s3_bucket()

    def test_disabling_retention_preserves_other_rules(self):
        from unittest.mock import patch
        settings = self._settings()
        settings.write({'aws_s3_bucket': 'retention', 'aws_region': 'us-east-1', 's3_retention_days': 0})
        with patch.object(type(settings), '_get_s3_client') as get_client:
            client = get_client.return_value
            client.get_bucket_lifecycle_configuration.return_value = {
                'Rules': [{'ID': 'customer'}, {'ID': 'connect-recordings-retention'}],
            }
            settings.action_provision_s3_bucket()
            client.put_bucket_lifecycle_configuration.assert_called_once_with(
                Bucket=settings.aws_s3_bucket_name, LifecycleConfiguration={'Rules': [{'ID': 'customer'}]})
