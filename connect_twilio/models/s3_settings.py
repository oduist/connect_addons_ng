# -*- coding: utf-8 -*-
from odoo import fields, models, api
from odoo.exceptions import ValidationError

from . import s3_utils
from .twilio_api import require_admin


class Settings(models.Model):
    _inherit = 'connect.settings'

    s3_recordings_enabled = fields.Boolean(
        string="Store recordings in S3",
        help="Turn on to configure and use AWS S3 storage (reveals the settings "
             "below). Recordings are read from S3 only once a bucket is configured "
             "and Twilio uploads there; otherwise they keep playing from Twilio.",
    )
    aws_access_key_id = fields.Char(string="AWS Access Key ID", groups="connect.group_admin")
    aws_secret_access_key = fields.Char(
        string="AWS Secret Access Key", groups="base.group_erp_manager"
    )
    display_aws_secret_access_key = fields.Char(groups="connect.group_admin")
    aws_region = fields.Selection(
        selection=[
            ("eu-central-1", "EU (Frankfurt)"),
            ("eu-west-1", "EU (Ireland)"),
            ("us-east-1", "US East (N. Virginia)"),
            ("us-west-2", "US West (Oregon)"),
            ("ap-southeast-1", "Asia Pacific (Singapore)"),
        ],
        string="AWS Region", default="eu-central-1", required=True,
    )
    aws_s3_bucket_prefix = fields.Char(
        string="S3 Bucket Prefix", default=lambda self: s3_utils.S3_BUCKET_PREFIX,
        help="Bucket names are forced to start with this prefix, and the IAM policy "
             "above is scoped to it. Default 'oduist-connect-'. Set your own to match "
             "an existing IAM naming convention (leave empty to use the default).",
    )
    aws_s3_bucket = fields.Char(
        string="S3 Bucket Name",
        help="The bucket name (or just a suffix). The prefix above is combined with "
             "it dynamically to form the full bucket name shown below.",
    )
    aws_s3_bucket_name = fields.Char(
        string="Full Bucket Name", compute="_compute_aws_s3_bucket_name", readonly=True,
        help="Actual bucket = prefix + name. Used for provisioning, the S3 URL and "
             "playback.",
    )
    aws_s3_prefix = fields.Char(string="S3 Folder (prefix)", default="recordings")
    s3_retention_days = fields.Integer(
        string="Retention (days)", default=0,
        help="0 = keep forever. >0 sets an S3 lifecycle rule that deletes the audio "
             "file after N days (the recording row and transcript are kept).",
    )
    aws_s3_url = fields.Char(
        string="S3 URL (paste into Twilio)", compute="_compute_aws_s3_url", readonly=True,
    )
    aws_iam_policy = fields.Text(
        string="AWS IAM Policy", compute="_compute_aws_iam_policy", readonly=True,
        help="Least-privilege policy to attach to the AWS IAM user whose access "
             "key you enter below. Copy it into IAM -> Users -> Add inline policy.",
    )
    def _effective_s3_prefix(self):
        """The bucket prefix actually in force (blank field falls back)."""
        self.ensure_one()
        return self.aws_s3_bucket_prefix or s3_utils.S3_BUCKET_PREFIX

    @api.depends("aws_s3_bucket", "aws_s3_bucket_prefix")
    def _compute_aws_s3_bucket_name(self):
        for rec in self:
            rec.aws_s3_bucket_name = s3_utils.normalize_bucket_name(
                rec.aws_s3_bucket, rec._effective_s3_prefix()
            )

    @api.depends("aws_s3_bucket_name", "aws_region", "aws_s3_prefix")
    def _compute_aws_s3_url(self):
        for rec in self:
            if rec.aws_s3_bucket_name and rec.aws_region:
                rec.aws_s3_url = s3_utils.build_s3_url(
                    rec.aws_s3_bucket_name, rec.aws_region, rec.aws_s3_prefix
                )
            else:
                rec.aws_s3_url = False

    @api.depends("aws_s3_bucket_prefix")
    def _compute_aws_iam_policy(self):
        for rec in self:
            rec.aws_iam_policy = s3_utils.build_iam_policy(rec._effective_s3_prefix())

    def open_s3_form(self):
        require_admin(self, "read")
        rec = self.search([])
        if not rec:
            rec = self.sudo().with_context(no_constrains=True).create({})
        else:
            rec = rec[0]
        return {
            "type": "ir.actions.act_window",
            "res_model": "connect.settings",
            "res_id": rec.id,
            "name": "S3 Storage",
            "view_mode": "form",
            "view_id": self.env.ref("connect_twilio.connect_s3_settings_form").id,
            "target": "current",
        }

    def _get_s3_client(self):
        """boto3 S3 client built from the singleton settings.

        Imported lazily: boto3 is only needed once S3 storage is configured,
        so Twilio users who never enable it do not need the package installed.
        """
        try:
            import boto3
        except ImportError as e:
            raise ValidationError(
                "S3 recording storage needs the 'boto3' Python package. "
                "Install it on the Odoo server and restart Odoo."
            ) from e
        rec = self.env["connect.settings"].sudo().search([], limit=1)
        # Preserve the SDK credential chain for deployments reading with
        # an IAM role. An incomplete explicit pair must never use that role.
        if bool(rec.aws_access_key_id) != bool(rec.aws_secret_access_key):
            raise ValidationError("Complete the AWS access key and secret pair.")
        return boto3.client(
            "s3",
            aws_access_key_id=rec.aws_access_key_id,
            aws_secret_access_key=rec.aws_secret_access_key,
            region_name=rec.aws_region,
        )

    def action_provision_s3_bucket(self):
        """Create and configure the bucket: private, SSE-S3, optional lifecycle.

        Idempotent — re-running it on an existing bucket re-applies the
        configuration instead of failing.
        """
        self.ensure_one()
        require_admin(self)
        if not (self.aws_s3_bucket and self.aws_region):
            raise ValidationError("Set S3 bucket name and region first.")
        # The client is built first so a missing boto3 fails with a clear
        # message; botocore ships with boto3.
        s3 = self._get_s3_client()
        from botocore.exceptions import ClientError
        prefix = self._effective_s3_prefix()
        bucket = self.aws_s3_bucket_name
        try:
            if self.aws_region == "us-east-1":
                # us-east-1 rejects an explicit LocationConstraint.
                s3.create_bucket(Bucket=bucket)
            else:
                s3.create_bucket(
                    Bucket=bucket,
                    CreateBucketConfiguration={"LocationConstraint": self.aws_region},
                )
        except ClientError as e:
            code = e.response["Error"]["Code"]
            if code == "AccessDenied":
                # By far the most common failure: the IAM policy's Resource ARN
                # does not match the auto-added prefix. Say so explicitly.
                raise ValidationError(
                    "AWS denied s3:CreateBucket for '%s'. The '%s' prefix is added "
                    "automatically, so this usually means the IAM policy is not "
                    "attached to this key, or its Resource ARN uses a different "
                    "prefix. Allow s3:CreateBucket on 'arn:aws:s3:::%s*'.\n\n%s"
                    % (bucket, prefix, prefix, e)
                )
            if code == "BucketAlreadyExists":
                # Bucket names are global. This one belongs to somebody else.
                raise ValidationError(
                    "The bucket name '%s' is taken by another AWS account. "
                    "Choose a different name." % bucket
                ) from e
            if code != "BucketAlreadyOwnedByYou":
                raise ValidationError("S3 create_bucket failed: %s" % e)
        try:
            self._configure_s3_bucket(s3, bucket)
        except ClientError as e:
            raise ValidationError(
                "The bucket '%s' exists, but AWS rejected its configuration. Check the "
                "IAM policy and provision again.\n\n%s" % (bucket, e)
            ) from e
        self.connect_notify(
            "S3 bucket '%s' provisioned." % bucket, notify_uid=self.env.uid
        )
        return True

    def _configure_s3_bucket(self, s3, bucket):
        """Block public access, encrypt and set retention on an owned bucket."""
        from botocore.exceptions import ClientError
        s3.put_public_access_block(
            Bucket=bucket,
            PublicAccessBlockConfiguration={
                "BlockPublicAcls": True, "IgnorePublicAcls": True,
                "BlockPublicPolicy": True, "RestrictPublicBuckets": True,
            },
        )
        s3.put_bucket_encryption(
            Bucket=bucket,
            ServerSideEncryptionConfiguration={
                "Rules": [
                    {"ApplyServerSideEncryptionByDefault": {"SSEAlgorithm": "AES256"}}
                ]
            },
        )
        try:
            existing = s3.get_bucket_lifecycle_configuration(Bucket=bucket).get('Rules', [])
        except ClientError as error:
            if error.response.get('Error', {}).get('Code') != 'NoSuchLifecycleConfiguration':
                raise ValidationError('Cannot read S3 lifecycle rules: %s' % error) from error
            existing = []
        rules = [rule for rule in existing if rule.get('ID') != 'connect-recordings-retention']
        if self.s3_retention_days > 0:
            rules.extend(s3_utils.build_lifecycle_config(
                self.aws_s3_prefix, self.s3_retention_days)['Rules'])
        if rules != existing:
            if rules:
                s3.put_bucket_lifecycle_configuration(Bucket=bucket, LifecycleConfiguration={'Rules': rules})
            else:
                s3.delete_bucket_lifecycle(Bucket=bucket)
