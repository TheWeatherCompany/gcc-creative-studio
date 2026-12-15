# Copyright 2025 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

# 1. Creates the Firebase Hosting site to deploy to
resource "google_firebase_hosting_site" "this" {
  provider = google-beta
  project = var.firebase_project_id
  site_id = var.firebase_site_id
}

# 2. Create a dedicated Service Account for the frontend trigger
resource "google_service_account" "trigger_sa" {
  account_id   = "${var.resource_prefix}-${var.environment}-trig"
  display_name = "SA for ${var.service_name} Trigger (${var.environment})"
}

# 3. Create the build trigger
resource "google_cloudbuild_trigger" "this" {
  name            = "${var.service_name}-trigger"
  location        = var.gcp_region
  service_account = google_service_account.trigger_sa.id
  filename        = var.cloudbuild_yaml_path
  substitutions   = var.build_substitutions

  repository_event_config {
    repository = var.source_repository_id # Uses the ID passed from the platform
    push {
      branch = "^${var.github_branch_name}$"
    }
  }

  included_files = var.included_files_glob
}

# 4. Give the trigger SA permission to deploy to Firebase Hosting
resource "google_project_iam_member" "firebase_admin" {
  project = var.gcp_project_id
  role    = "roles/firebasehosting.admin"
  member  = "serviceAccount:${google_service_account.trigger_sa.email}"
}

# 5. Give the trigger SA permission to write logs
resource "google_project_iam_member" "logging_writer" {
  project = var.gcp_project_id
  role    = "roles/logging.logWriter"
  member  = "serviceAccount:${google_service_account.trigger_sa.email}"
}

# 5b. Let the deploy guard (scripts/ci/deploy_guard.py) describe its own build
# and list newer builds of the same trigger. Read-only.
resource "google_project_iam_member" "cloudbuild_viewer" {
  project = var.gcp_project_id
  role    = "roles/cloudbuild.builds.viewer"
  member  = "serviceAccount:${google_service_account.trigger_sa.email}"
}

# 6. Optionally serve the site from a vanity hostname.
#
# Creating this resource does not make the domain live. Firebase responds with
# the DNS records it wants (a TXT challenge to prove ownership, then A records
# pointing at its edge), which are surfaced in the `custom_domain_dns_updates`
# output for whoever administers the zone. Provisioning finishes on Google's
# side once those records resolve.
resource "google_firebase_hosting_custom_domain" "this" {
  count = var.custom_domain != "" ? 1 : 0

  provider      = google-beta
  project       = var.firebase_project_id
  site_id       = google_firebase_hosting_site.this.site_id
  custom_domain = var.custom_domain

  # The zone is administered outside Terraform, so the records cannot exist
  # yet on the first apply. Waiting would just burn the 20 minute create
  # timeout and then fail, leaving the domain half-registered.
  wait_dns_verification = false
}
