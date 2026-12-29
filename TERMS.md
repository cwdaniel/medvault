# MedVault: terms and how your data is used

MedVault is free software that people run on their own computer, for themselves and their household. This page is for everybody who
connects their MyChart to a MedVault, and for the hospitals it connects to.

**Who is who.** "The operator" is whoever runs the MedVault you use, usually somebody in your household. They registered it with Epic,
and your data is on their server. The people who write MedVault run no server for it and receive no data from it.

## What MedVault gets

When you connect, you sign in on your hospital's own page and decide there whether to allow access, and for how long. MedVault never
sees your password. It then reads:

- your name and date of birth, to check whose records these are
- visits, clinical notes, test results and vital signs
- medicines, allergies, conditions, vaccines and procedures
- your providers and care team, and what the hospital's directory says about them
- everything else MyChart shares with an app: insurance, care plans and goals, implants and devices, pharmacy fills, orders and referrals,
  questionnaires, lifestyle, and the family and contacts on your record

It only reads. It changes nothing at the hospital.

If you allow lasting access, MedVault looks for new records about once a day, until the time you chose runs out or you end it.

## What it is used for

- To show you your records, and to anybody you share them with in MedVault.
- To answer your questions and prepare for visits with an AI model that runs on the operator's own equipment.
- For tools that people in your household build on top of it.

Nothing else. Your data isn't sold, isn't used for advertising, and isn't used to train AI models.

## Where it is, and who can see it

- Your data is stored on the operator's server. MedVault sends it to nobody else, with one exception that somebody has to press a button for:
  looking up a provider sends their name and the states to look in, or their NPI, to the US government's public list of providers (NPPES). Asking
  for a provider's public record sends their NPI, or name and city or state, to Medicare, Open Payments, NIH, PubMed and ClinicalTrials.gov,
  and opens their page on hospitals' websites, as a browser would. None of this says
  whose provider that is.
- In MedVault, you see it, and so do the people a profile is shared with.
- The operator can read the files on the server, because MedVault doesn't encrypt them. Only connect to a MedVault run by somebody
  you trust.

## How long it is kept, and how to stop

Your data is kept until it is deleted. You can, at any time:

- **Stop:** press **Disconnect** in MedVault, under Health records. You can also remove the app in MyChart, under linked apps.
- **Delete:** choose to delete the records when you disconnect, delete single records, or delete the whole profile.
- **Correct:** change a record in MedVault. To correct the original, ask your hospital.

Copies in the operator's backups stay until the operator deletes them.

## Terms

- MedVault is not a medical device and gives no medical advice. What its AI writes can be wrong or incomplete. Ask your doctor before
  you act on it. In an emergency, call your local emergency number.
- Only connect records that are yours, or that you are allowed to see, such as your child's.
- MedVault comes without any warranty, under the [GNU Affero General Public License v3.0](LICENSE).

## Questions

About your data, ask the operator of the MedVault you use. About the software, open an
[issue on GitHub](https://github.com/cwdaniel/medvault/issues), and leave out anything about your health: that page is public.
