# Compare scans over time, and make a report

MedVault can line up the same kind of scan from different dates (for example a brain FLAIR from 2024 and from 2026, or two chest X-rays) so you can flip between them and bring the pictures to your doctor.

**Prepare a pair.** Click **Compare over time** in the sidebar. Pairs MedVault found in your library are listed on the left under "Found in your library". Press **Prepare** on one. MedVault rotates and shifts the older scan onto the newest one; 3D scans take a few minutes, 2D stacks and X-rays seconds. The newest date is always the reference: older dates are on the left (blue labels), the newest on the right (amber). Only like is compared with like: the same sequence, and pre-contrast is never paired with post-contrast. Two related but not identical techniques (GRE and SWI) are marked "related technique, not identical".

**Look at it.** Choose **Side by side**, **Overlay** (with a fade slider or **Flicker**) or **Difference**. The wheel, arrow keys or slider move every picture together. Right-drag changes brightness and contrast for all panes. Every picture is labelled with its date, sequence and scanner (manufacturer, model, field strength).

**The alignment badge.** After preparing, the right-hand panel says "Alignment looks good" or "Alignment may be off", with a score from 0 to 1. The score compares the outlines of the two scans (their edges) inside the head, so it is not fooled by different brightness. It reads "may be off" when the score is low, or when the older scan covers less than half of the newer one (there is nothing to match against over the rest). If it says to prepare the comparison again (it was made by an older version of MedVault), press **Prepare again**. You can always overrule it with **Looks good** / **Looks off**.

**Differences between scanners are not changes.** Different machines and field strengths (1.5T vs 3T) give different brightness and contrast, so MedVault matches the brightness before comparing and says so in the report. The colours on a Difference picture show where the brightness differs after matching; they are a guide, not a measurement. **ADC maps are never brightness-matched**, since their values are measurements; their differences are shown in x10^-3 mm2/s. 2D stacks are never invented between slices: the older side shows its nearest real slice, and a note appears when it is some millimetres away.

**AI comparison.** **Compare with AI** asks the local vision model to describe the two images. It is a description, not a diagnosis, and it can be wrong.

## Reports

**Add slices and export the PDF.** Write an optional note, then press **Add to report**: pick a report or start a new one. Open **Reports** in the sidebar to see your report: edit the title and "About this appointment / my questions", add notes, reorder or remove slices, then press **Download PDF**. The PDF has a cover page (the studies and scanners compared), one block per slice, a colour legend on difference pictures, and a footer on every page. Nothing leaves your PC except the file you download and hand over yourself.
