import { useEffect } from 'react'
import { Link } from 'react-router-dom'

export default function DataDeletionPage() {
  useEffect(() => {
    document.title = 'Data Deletion Instructions | Hungry Learner'
  }, [])

  return (
    <div className="max-w-4xl mx-auto px-4 sm:px-6 lg:px-8 py-10 sm:py-14">
      <div className="bg-white rounded-2xl border border-gray-200 shadow-sm p-6 sm:p-10">
        <div className="border-b border-gray-200 pb-6 mb-8">
          <p className="text-xs font-semibold uppercase tracking-wider text-blue-600 mb-2">Legal</p>
          <h1 className="text-3xl font-bold text-gray-900 mb-2">User Data Deletion Instructions</h1>
          <p className="text-sm text-gray-500">
            Last updated: November 30, 2026 &middot; Platform: Hungry Learner (
            <a href="https://hungrylearner.in/" className="text-blue-600 hover:underline">
              https://hungrylearner.in/
            </a>
            )
          </p>
        </div>

        <div className="space-y-8 text-gray-700 text-sm sm:text-base leading-relaxed">
          <section>
            <h2 className="text-xl font-semibold text-gray-900 mb-3">1. What Personal Information Can Be Deleted</h2>
            <p className="mb-2">
              Hungry Learner does not currently provide an automated self-service account deletion button in the
              application. Instead, you (or a parent/legal guardian on behalf of a minor) may request manual deletion
              of personal information we hold, including:
            </p>
            <ul className="list-disc pl-5 space-y-1.5">
              <li>Your Hungry Learner user profile record (email, display/contribution name, profile photo URL, and Firebase UID link).</li>
              <li>Your WhatsApp conversation session, inbound webhook event logs, and outbound message records tied to your phone number.</li>
              <li>Attribution or personal details associated with your user-submitted content, where applicable.</li>
            </ul>
          </section>

          <section>
            <h2 className="text-xl font-semibold text-gray-900 mb-3">2. How to Submit a Deletion Request</h2>
            <p className="mb-3">
              Send an email to our official contact address:{' '}
              <a href="mailto:hungrylearner786@gmail.com" className="text-blue-600 hover:underline font-medium">
                hungrylearner786@gmail.com
              </a>
            </p>
            <div className="bg-gray-50 border border-gray-200 rounded-xl p-4 text-sm space-y-1.5">
              <p><strong>To:</strong> hungrylearner786@gmail.com</p>
              <p><strong>Subject:</strong> Data Deletion Request - Hungry Learner</p>
              <p><strong>Include:</strong> Which data you want deleted (Website Account, WhatsApp Data, or Both) and your identifying details below.</p>
            </div>
          </section>

          <section>
            <h2 className="text-xl font-semibold text-gray-900 mb-3">3. How Users Can Identify Themselves</h2>
            <ul className="list-disc pl-5 space-y-1.5">
              <li>
                <strong>For Website / Firebase Account Data:</strong> Email us from the exact Google email address used
                to sign in to Hungry Learner so we can verify account ownership.
              </li>
              <li>
                <strong>For WhatsApp Bot Data:</strong> Provide your full WhatsApp phone number in E.164 format (for
                example, <code className="text-xs bg-gray-100 px-1.5 py-0.5 rounded">+91XXXXXXXXXX</code>). We may
                request a quick verification step to confirm you control that number.
              </li>
              <li>
                <strong>For Parents / Guardians of Minors:</strong> State your relationship to the student and provide the
                student&apos;s account email or WhatsApp phone number for verification.
              </li>
            </ul>
          </section>

          <section>
            <h2 className="text-xl font-semibold text-gray-900 mb-3">4. How WhatsApp-Related Information Is Handled</h2>
            <p>
              Upon verifying your phone number, we delete your active session record (
              <code className="text-xs bg-gray-100 px-1.5 py-0.5 rounded">whatsapp_sessions</code>) and any retained
              inbound/outbound message records (<code className="text-xs bg-gray-100 px-1.5 py-0.5 rounded">whatsapp_webhook_events</code>{' '}
              and <code className="text-xs bg-gray-100 px-1.5 py-0.5 rounded">whatsapp_outbound_messages</code>)
              associated with your phone number in our Supabase PostgreSQL database.
            </p>
          </section>

          <section>
            <h2 className="text-xl font-semibold text-gray-900 mb-3">5. How Firebase Account Information Is Handled</h2>
            <p>
              Upon verifying your Google email address, an administrator manually deletes or anonymizes your profile
              record in our Supabase <code className="text-xs bg-gray-100 px-1.5 py-0.5 rounded">users</code> table
              (and linked portal activity records such as conversations, community posts/comments, or submission
              attribution, as requested) and deletes your authentication entry from our Firebase Authentication console.
            </p>
          </section>

          <section>
            <h2 className="text-xl font-semibold text-gray-900 mb-3">6. Review Process &amp; Response Timeline</h2>
            <p>
              We review every deletion request manually to verify identity and prevent unauthorized deletion of another
              user&apos;s account or phone history. Our target is to process and respond to verified deletion requests
              within <strong>30 days</strong> of receiving complete verification details.
            </p>
          </section>

          <section>
            <h2 className="text-xl font-semibold text-gray-900 mb-3">7. Information Retained &amp; Third-Party Providers</h2>
            <p className="mb-2">
              Certain non-personal or legitimately required information may be retained even after a deletion request:
            </p>
            <ul className="list-disc pl-5 space-y-1.5">
              <li>
                Aggregate, non-personal statistics (such as monthly WhatsApp message totals or anonymous resource
                download counts) and published educational PDFs (with personal contributor attribution removed or
                anonymized upon request).
              </li>
              <li>
                Security, moderation, or administrative audit logs where retention is legitimately or legally necessary.
              </li>
              <li>
                <strong>Third-Party Providers:</strong> Deleting data from Hungry Learner&apos;s database does not
                automatically erase data independently retained by third-party providers (such as Meta Platforms for
                WhatsApp message transport, Google/Firebase, Supabase, or Vercel) under their own privacy policies and
                retention schedules.
              </li>
            </ul>
          </section>

          <section>
            <h2 className="text-xl font-semibold text-gray-900 mb-3">8. Confirmation</h2>
            <p>
              Once your verified request has been completed, we will send you a confirmation email from{' '}
              <a href="mailto:hungrylearner786@gmail.com" className="text-blue-600 hover:underline">
                hungrylearner786@gmail.com
              </a>
              .
            </p>
          </section>
        </div>

        <div className="mt-10 pt-6 border-t border-gray-200 flex flex-wrap gap-4 text-sm">
          <Link to="/privacy-policy" className="text-blue-600 hover:underline font-medium">
            Privacy Policy &rarr;
          </Link>
          <Link to="/terms-of-service" className="text-blue-600 hover:underline font-medium">
            Terms of Service &rarr;
          </Link>
        </div>
      </div>
    </div>
  )
}
