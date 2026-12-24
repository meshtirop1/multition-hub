"""
First words of the three division home pages. Used by 0005 only; edit the live text in the admin.

They follow the approved designs, without claims that nothing in the platform supports yet.
"""

# Section, title, text, note.
HOME_WORDS = {
    'health': [
        ('hero', 'Clinical AI that a doctor can question',
         'We label medical data, test clinical models and build hospital software. Every result shows its evidence '
         'and goes to a clinician before it reaches a patient.', ''),
        ('services', 'Services for hospitals and research teams', '', ''),
        ('service', 'Medical data annotation',
         'X-rays, ECG traces, ultrasound and clinical text, labelled to your guide.',
         'Data is de-identified before anyone opens it'),
        ('service', 'Clinical AI validation',
         'We test your model on data it has never seen and report where it fails.',
         'Results broken down by patient group'),
        ('service', 'Hospital software',
         'Records, wards, pharmacy, insurance claims and a patient portal.', ''),
        ('products', 'Products, at their real stage',
         'None of these is a cleared medical device. Each must pass every safety gate before patient use.', ''),
        ('journals', 'Open-access journals',
         'Double-blind review by at least two people, and a named editor behind every decision.', ''),
        ('internships', 'Learn clinical AI on real projects',
         'Interns work with de-identified data only, under a named supervisor.', ''),
    ],
    'agriculture': [
        ('hero', 'See the field before the field tells you',
         'Drone and satellite pictures, soil readings and weather, turned into a clear next step for growers and '
         'co-operatives.', ''),
        ('services', 'What we do for growers and agribusiness', '', ''),
        ('service', 'Field image labelling',
         'Drone, satellite and leaf photos, labelled to your guide and checked before you get them.', ''),
        ('service', 'Crop disease models', 'Trained on the crops you grow, tested on your farms.', ''),
        ('service', 'Yield forecasts', 'Season outlook by plot, ward or county.', ''),
        ('service', 'Farm records', 'Inputs, harvest and payments for co-operatives.', ''),
        ('service', 'Research partnerships', 'Field trials designed, run and published together.', ''),
        ('promise', 'Farm data belongs to the farmer',
         "A farm's location is hidden from the people who label its pictures.\n\n"
         'Farmers agree before their data is used, and can take it back.\n\n'
         'Results go back to the farm, in the language the farmer reads.', ''),
        ('planned_journal', 'Our first agriculture journal is forming its board',
         'We are looking for an editor-in-chief and reviewers in agronomy, remote sensing, soil science and food '
         'systems.', 'Journal of Smart Agriculture & Food Systems'),
        ('internships', 'Spend a season with us as an intern', '', ''),
    ],
    'transport': [
        ('hero', 'Plan the road from how people really move',
         'We turn road video, vehicle data and passenger counts into safer junctions, better timetables and fuller '
         'vehicles.', ''),
        ('services', 'From raw video to a working plan', '', ''),
        ('service', 'Traffic video labelling', 'Vehicles, people, signs and lanes, marked frame by frame.', ''),
        ('service', 'Fleet analytics', 'Fuel, routes, maintenance and driver safety in one view.', ''),
        ('service', 'Demand forecasting', 'How many passengers, on which route, at what hour.', ''),
        ('service', 'Road safety studies', 'Near misses counted before they become crashes.', ''),
        ('promise', 'Nobody is followed',
         'Faces and number plates are blurred before a person sees the video. We count journeys, never individuals.',
         ''),
        ('planned_journal', 'A new journal for intelligent transport',
         'The Journal of Intelligent Transport & Mobility is in preparation. We are looking for an editor-in-chief '
         'and a founding board.', 'Journal of Intelligent Transport & Mobility'),
        ('internships', 'Intern on a live route',
         'Label data, measure a junction, and present what you found to the team.', ''),
    ],
}
