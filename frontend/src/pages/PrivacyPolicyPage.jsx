import { useEffect } from 'react'
import { Link } from 'react-router-dom'

export default function PrivacyPolicyPage() {
  useEffect(() => {
    document.title = 'Privacy Policy | Hungry Learner'
  }, [])

  return (
    <div className="max-w-4xl mx-auto px-4 sm:px-6 lg:px-8 py-10 sm:py-14">
      <div className="bg-white rounded-2xl border border-gray-200 shadow-sm p-6 sm:p-10">
        <div className="border-b border-gray-200 pb-6 mb-8">
          <p className="text-xs font-semibold uppercase tracking-wider text-blue-600 mb-2">Legal</p>
          <h1 className="text-3xl font-bold text-gray-900 mb-2">Privacy Policy</h1>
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
            <h2 className="text-xl font-semibold text-gray-900 mb-3">1. Introduction to Hungry Learner</h2>
            <p>
              Hungry Learner (<a href="https://hungrylearner.in/" className="text-blue-600 hover:underline">https://hungrylearner.in/</a>)
              is an educational platform built to help Tamil Nadu State Board students (Classes 9 to 12) access
              question papers, answer keys, study materials, official notices, and educational updates, both on the web
              and through our official WhatsApp service.
            </p>
            <p className="mt-2">
              This Privacy Policy explains what information we actually collect, how we use and store it, who helps
              process it, and how you can request deletion of your personal data.
            </p>
          </section>

          <section>
            <h2 className="text-xl font-semibold text-gray-900 mb-3">2. Information Collected from Visitors and Users</h2>
            <p className="mb-2">When you browse the Hungry Learner website without signing in, we collect limited technical and usage data:</p>
            <ul className="list-disc pl-5 space-y-1.5">
              <li>
                <strong>First-Party Usage Analytics:</strong> Our website generates a temporary browser-tab session
                identifier in <code className="text-xs bg-gray-100 px-1.5 py-0.5 rounded">sessionStorage</code> and logs
                first-party events (such as page views, paper views, and resource interactions) to our backend.
              </li>
              <li>
                <strong>Search Queries &amp; Downloads:</strong> Search terms entered on the platform and resource
                download events are logged to help improve catalog availability and measure resource usage.
              </li>
              <li>
                <strong>Community &amp; Submissions:</strong> If you submit study materials, question papers, community
                posts, comments, votes, or content reports while signed in, we store the submitted content, optional
                contributor attribution name, and moderation records.
              </li>
            </ul>
          </section>

          <section>
            <h2 className="text-xl font-semibold text-gray-900 mb-3">3. Firebase Authentication and Account Information</h2>
            <p>
              Sign-in on Hungry Learner is handled through <strong>Firebase Authentication</strong> (Google Sign-In).
              When you sign in, we receive and store your Firebase user identifier (UID), email address, display name,
              and profile photo URL in our database so you can submit materials, manage your public contribution name,
              participate in community features, and view your contributions.
            </p>
            <p className="mt-2">
              Firebase Authentication is used strictly for authentication and session persistence;{' '}
              <code className="text-xs bg-gray-100 px-1.5 py-0.5 rounded">getAnalytics()</code> is not initialized in our
              frontend Firebase client.
            </p>
          </section>

          <section>
            <h2 className="text-xl font-semibold text-gray-900 mb-3">4. Admin Account Information</h2>
            <p>
              Authorized administrators sign in via Google / Firebase Authentication and are verified server-side against
              approved administrator roles. For security and governance accountability, administrative actions (such as
              content approvals or role updates) are recorded in internal admin activity logs, which may include the
              request IP address and browser user-agent string.
            </p>
          </section>

          <section>
            <h2 className="text-xl font-semibold text-gray-900 mb-3">5. WhatsApp Phone Numbers and Incoming Messages</h2>
            <p className="mb-2">
              When you message the Hungry Learner WhatsApp Bot (powered by the Meta WhatsApp Cloud API), we receive and
              process:
            </p>
            <ul className="list-disc pl-5 space-y-1.5">
              <li>Your WhatsApp E.164 phone number.</li>
              <li>Incoming message content and interactive menu selections (class, resource type, subject, exam/category, and selected file).</li>
              <li>Temporary conversation navigation state (automatically reset after 15 minutes of inactivity), 24-hour customer service window timestamps, and per-student daily rate-limiting counters.</li>
            </ul>
          </section>

          <section>
            <h2 className="text-xl font-semibold text-gray-900 mb-3">6. WhatsApp Message Processing and Delivery Statuses</h2>
            <p>
              Incoming Meta webhooks are verified using HMAC-SHA256 signatures and persisted before processing so
              messages are handled reliably without duplicate replies. We track outbound interactive menus and PDF
              document dispatches along with Meta delivery statuses (such as accepted, delivered, read, or failed) and
              aggregate monthly usage counts.
            </p>
          </section>

          <section>
            <h2 className="text-xl font-semibold text-gray-900 mb-3">7. Supabase Database and File Storage</h2>
            <p>
              Platform data is stored in PostgreSQL hosted on <strong>Supabase</strong>. Published question papers,
              study materials, official notices, and news media are stored in public Supabase Storage buckets, while
              pending user-submitted files awaiting review are stored in a private submissions bucket. WhatsApp session,
              event, outbound, and quota tables are protected by PostgreSQL Row-Level Security (RLS) with client-role
              access revoked so only the backend server can access them.
            </p>
          </section>

          <section>
            <h2 className="text-xl font-semibold text-gray-900 mb-3">8. Educational Materials and Question Paper Downloads</h2>
            <p>
              Students can browse and download published PDFs on the website without creating an account, or request
              published PDFs directly via WhatsApp. Download counts are recorded to reflect resource popularity.
            </p>
          </section>

          <section>
            <h2 className="text-xl font-semibold text-gray-900 mb-3">9. Purpose of Processing Personal Information</h2>
            <ul className="list-disc pl-5 space-y-1.5">
              <li>To deliver requested question papers, answer keys, and study materials via web and WhatsApp.</li>
              <li>To authenticate contributors and administrators and attribute approved submissions.</li>
              <li>To enforce abuse prevention, rate limits, and WhatsApp service-window/quota protections.</li>
              <li>To maintain platform security, reliability, and content moderation.</li>
            </ul>
          </section>

          <section>
            <h2 className="text-xl font-semibold text-gray-900 mb-3">10. Third-Party Service Providers</h2>
            <p className="mb-2">Hungry Learner relies on the following third-party infrastructure and API providers:</p>
            <ul className="list-disc pl-5 space-y-1.5">
              <li><strong>Meta Platforms, Inc. (WhatsApp Cloud API):</strong> Delivers WhatsApp messages and PDF documents and sends webhook events/status updates.</li>
              <li><strong>Google Firebase:</strong> Provides Google Sign-In authentication and identity token verification.</li>
              <li><strong>Supabase:</strong> Hosts our PostgreSQL database and file storage buckets.</li>
              <li><strong>Vercel:</strong> Hosts the Hungry Learner web frontend and FastAPI serverless backend.</li>
            </ul>
          </section>

          <section>
            <h2 className="text-xl font-semibold text-gray-900 mb-3">11. Data Storage, Security and Retention</h2>
            <p>
              We apply technical safeguards including HTTPS encryption in transit, HMAC-SHA256 webhook signature
              verification, server-side Firebase token validation, and PostgreSQL Row-Level Security on WhatsApp tables.
            </p>
            <p className="mt-2">
              For WhatsApp webhook logs, our backend retention cleanup is configured to remove completed webhook events
              and reconciled status records after <strong>7 days</strong>, and failed or unreconciled records after{' '}
              <strong>30 days</strong>. Other platform records (such as user profiles, submissions, analytics events,
              search queries, download logs, and admin activity logs) are retained only as long as necessary for the
              purposes described in this policy and subject to applicable legal requirements.
            </p>
          </section>

          <section>
            <h2 className="text-xl font-semibold text-gray-900 mb-3">12. Data Deletion and User Rights</h2>
            <p>
              You may request access to, correction of, or deletion of personal information associated with your
              Hungry Learner account or WhatsApp phone number. Full instructions are available on our{' '}
              <Link to="/data-deletion" className="text-blue-600 hover:underline font-medium">
                Data Deletion Instructions
              </Link>{' '}
              page, or by emailing{' '}
              <a href="mailto:hungrylearner786@gmail.com" className="text-blue-600 hover:underline">
                hungrylearner786@gmail.com
              </a>
              .
            </p>
          </section>

          <section>
            <h2 className="text-xl font-semibold text-gray-900 mb-3">13. Children&apos;s Privacy</h2>
            <p>
              Hungry Learner is designed for Tamil Nadu State Board students in Classes 9 to 12, which includes minors.
              Students do not need to create an account to browse or download educational resources on the website.
              Where a minor signs in with a Google account or uses our WhatsApp service, a parent or legal guardian may
              contact us at{' '}
              <a href="mailto:hungrylearner786@gmail.com" className="text-blue-600 hover:underline">
                hungrylearner786@gmail.com
              </a>{' '}
              to review or request deletion of their child&apos;s personal information.
            </p>
          </section>

          <section>
            <h2 className="text-xl font-semibold text-gray-900 mb-3">14. Contact Information &amp; Policy Updates</h2>
            <p>
              If you have questions about this Privacy Policy or our data practices, contact us at{' '}
              <a href="mailto:hungrylearner786@gmail.com" className="text-blue-600 hover:underline">
                hungrylearner786@gmail.com
              </a>
              . We may update this policy from time to time to reflect platform or legal changes, and the updated date
              will be shown at the top of this page.
            </p>
          </section>
        </div>

        <div className="mt-10 pt-6 border-t border-gray-200 flex flex-wrap gap-4 text-sm">
          <Link to="/terms-of-service" className="text-blue-600 hover:underline font-medium">
            Terms of Service &rarr;
          </Link>
          <Link to="/data-deletion" className="text-blue-600 hover:underline font-medium">
            Data Deletion Instructions &rarr;
          </Link>
        </div>
      </div>
    </div>
  )
}
