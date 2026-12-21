import { Link } from "react-router-dom";

const sections = [
  {
    title: "Your consent",
    text: "A CV is processed only after you tick the consent box. You can delete it at any time.",
  },
  {
    title: "What is stored",
    text: "Your name, e-mail address and a protected form of your password; the text of your CVs (the uploaded file itself is not kept); the skills found and your decisions on them; work entries you add (job title, months and an occupation, never the employer); languages with an optional level; and your settings on the Jobs page.",
  },
  {
    title: "What is used for matching",
    text: "One CV at a time, which you choose (the newest one unless you switch): its confirmed skills and languages, plus the skills, languages and work entries you added yourself. Your other CVs stay stored but are not used until you switch to them. Your languages are only compared by name with the languages a job asks for and shown next to the job; they never change the order. Age, gender, religion, nationality, marital status, photographs and other personal characteristics are not used.",
  },
  {
    title: "Who sees your results",
    text: "Your job matches and work entries are visible to you only. Administrators see totals across all users, never one person's results. Staff who check how skill words are linked to ESCO may see single skill words found in CVs, without your name or the CV text.",
  },
  {
    title: "Deleting your data",
    text: "You can delete a CV on My profile; the skills found in it go with it, and so do the work entries taken from it unless you choose to keep them. Work entries you typed in yourself stay until you delete them. You can delete your account and all your data on My profile, under “Your data”. Backups made before a deletion keep the data until they are replaced.",
  },
  {
    title: "Job postings",
    text: "Jobs collected from public job sites are stored with e-mail addresses, phone numbers and contact names removed, together with a link to the original posting.",
  },
  {
    title: "Guidance, not hiring",
    text: "The results support your own career decisions. They are not shared with employers and are not used to select or reject candidates.",
  },
];

export function PrivacyPage() {
  return (
    <div className="mx-auto max-w-3xl">
      <section className="card animate-rise p-8">
      <h1 className="text-4xl font-semibold tracking-tight text-ink">Privacy</h1>
      <dl className="mt-6 space-y-5">
        {sections.map((section) => (
          <div key={section.title}>
            <dt className="font-semibold text-ink">{section.title}</dt>
            <dd className="mt-1 leading-7 text-ink">{section.text}</dd>
          </div>
        ))}
      </dl>
      <Link className="mt-6 inline-block link" to="/dashboard">
        Back to dashboard
      </Link>
      </section>
    </div>
  );
}
