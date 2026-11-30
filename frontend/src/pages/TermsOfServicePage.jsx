import { useEffect } from 'react'
import { Link } from 'react-router-dom'

export default function TermsOfServicePage() {
  useEffect(() => {
    document.title = 'Terms of Service | Hungry Learner'
  }, [])

  return (
    <div className="max-w-4xl mx-auto px-4 sm:px-6 lg:px-8 py-10 sm:py-14">
      <div className="bg-white rounded-2xl border border-gray-200 shadow-sm p-6 sm:p-10">
        <div className="border-b border-gray-200 pb-6 mb-8">
          <p className="text-xs font-semibold uppercase tracking-wider text-blue-600 mb-2">Legal</p>
          <h1 className="text-3xl font-bold text-gray-900 mb-2">Terms of Service</h1>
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
            <h2 className="text-xl font-semibold text-gray-900 mb-3">1. Acceptance of Terms</h2>
            <p>
              By accessing or using Hungry Learner (<a href="https://hungrylearner.in/" className="text-blue-600 hover:underline">https://hungrylearner.in/</a>)
              or interacting with the Hungry Learner WhatsApp Bot, you agree to be bound by these Terms of Service and
              our{' '}
              <Link to="/privacy-policy" className="text-blue-600 hover:underline">
                Privacy Policy
              </Link>
              . If you do not agree, please discontinue use of the platform.
            </p>
          </section>

          <section>
            <h2 className="text-xl font-semibold text-gray-900 mb-3">2. Educational Purpose of Hungry Learner</h2>
            <p>
              Hungry Learner is a free educational platform created to support Tamil Nadu State Board students in
              Classes 9 to 12 with question papers, answer keys, study materials, and educational notices.
            </p>
          </section>

          <section>
            <h2 className="text-xl font-semibold text-gray-900 mb-3">3. Appropriate Use of Educational Resources</h2>
            <p>
              Resources on Hungry Learner are provided for personal, non-commercial educational study and exam
              preparation. You agree not to resell, repackage, or commercially exploit materials hosted on the platform.
            </p>
          </section>

          <section>
            <h2 className="text-xl font-semibold text-gray-900 mb-3">4. User Responsibilities</h2>
            <ul className="list-disc pl-5 space-y-1.5">
              <li>Provide accurate information when signing in or submitting educational materials.</li>
              <li>Use community discussions, comments, and reporting tools respectfully and constructively.</li>
              <li>Do not upload unlawful, harmful, misleading, or infringing content.</li>
            </ul>
          </section>

          <section>
            <h2 className="text-xl font-semibold text-gray-900 mb-3">5. Accuracy and Availability of Resources</h2>
            <p>
              While we review submissions and strive to keep materials accurate and organized, educational papers,
              answer keys, and study notes are provided &ldquo;as is&rdquo; without warranties of completeness, error-free
              accuracy, or specific academic or examination outcomes.
            </p>
          </section>

          <section>
            <h2 className="text-xl font-semibold text-gray-900 mb-3">6. User-Contributed Materials</h2>
            <p>
              Users who submit question papers or study materials retain whatever rights they hold in their original
              contributions, and grant Hungry Learner a non-exclusive, royalty-free permission to host, review,
              attribute, and distribute those materials to students on the website and via our WhatsApp service. You
              must only submit materials you are permitted to share.
            </p>
          </section>

          <section>
            <h2 className="text-xl font-semibold text-gray-900 mb-3">7. Intellectual Property</h2>
            <p>
              Hungry Learner does not claim ownership over Tamil Nadu State Board examination papers, third-party
              educational publications, or user-contributed materials. Original platform code, branding, and site
              organization belong to Hungry Learner. If you believe any hosted material infringes your copyright, please
              contact{' '}
              <a href="mailto:hungrylearner786@gmail.com" className="text-blue-600 hover:underline">
                hungrylearner786@gmail.com
              </a>{' '}
              for prompt review and removal.
            </p>
          </section>

          <section>
            <h2 className="text-xl font-semibold text-gray-900 mb-3">8. WhatsApp Service Usage</h2>
            <p>
              Our WhatsApp Bot operates only in response to student-initiated messages within Meta&apos;s 24-hour
              customer service window. To ensure fair access and prevent abuse, daily per-user request limits and
              platform-wide monthly message limits apply. When limits are reached, resources remain accessible on{' '}
              <a href="https://hungrylearner.in/" className="text-blue-600 hover:underline">
                https://hungrylearner.in/
              </a>
              .
            </p>
          </section>

          <section>
            <h2 className="text-xl font-semibold text-gray-900 mb-3">9. Misuse, Spam and Abuse</h2>
            <p>
              You may not attempt to bypass rate limits, flood the WhatsApp bot or API endpoints with automated traffic,
              scrape bulk data aggressively, probe private storage/admin routes, or abuse community/reporting features.
            </p>
          </section>

          <section>
            <h2 className="text-xl font-semibold text-gray-900 mb-3">10. Service Availability &amp; Account Suspension</h2>
            <p>
              We may modify, pause, or discontinue any part of the website or WhatsApp service at any time for
              maintenance, quota protection, or security reasons. We reserve the right to suspend or restrict accounts
              or phone numbers that violate these Terms or engage in spam or abuse.
            </p>
          </section>

          <section>
            <h2 className="text-xl font-semibold text-gray-900 mb-3">11. Changes to Terms &amp; Contact Information</h2>
            <p>
              We may revise these Terms of Service from time to time by updating this page. Continued use of Hungry
              Learner after changes are posted constitutes acceptance of the updated Terms. For questions, contact{' '}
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
          <Link to="/data-deletion" className="text-blue-600 hover:underline font-medium">
            Data Deletion Instructions &rarr;
          </Link>
        </div>
      </div>
    </div>
  )
}
