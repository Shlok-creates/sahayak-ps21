-- 005_reference_lists.sql: Reference lists for courses, classes, and divisions (no user, question, or paper seed data)

BEGIN;

CREATE TABLE IF NOT EXISTS courses (
    id SERIAL PRIMARY KEY,
    name TEXT NOT NULL UNIQUE
);

CREATE TABLE IF NOT EXISTS classes (
    id SERIAL PRIMARY KEY,
    name TEXT NOT NULL UNIQUE
);

CREATE TABLE IF NOT EXISTS divisions (
    id SERIAL PRIMARY KEY,
    name TEXT NOT NULL UNIQUE
);

ALTER TABLE courses ENABLE ROW LEVEL SECURITY;
ALTER TABLE classes ENABLE ROW LEVEL SECURITY;
ALTER TABLE divisions ENABLE ROW LEVEL SECURITY;

INSERT INTO courses (name) VALUES
    ('B.A. (Bachelor of Arts)'),
    ('B.Sc. (Bachelor of Science)'),
    ('B.Com. (Bachelor of Commerce)'),
    ('BBA (Bachelor of Business Administration)'),
    ('BCA (Bachelor of Computer Applications)'),
    ('B.Sc. Computer Science'),
    ('B.Sc. Information Technology'),
    ('B.Sc. Cybersecurity'),
    ('B.Sc. Data Science'),
    ('B.Sc. Artificial Intelligence'),
    ('B.E. Computer Engineering'),
    ('B.E. Mechanical Engineering'),
    ('B.E. Civil Engineering'),
    ('B.E. Electrical Engineering'),
    ('B.E. Electronics and Communication Engineering'),
    ('B.E. Information Technology'),
    ('B.E. Chemical Engineering'),
    ('B.E. Instrumentation Engineering'),
    ('B.E. Automobile Engineering'),
    ('B.E. Aerospace Engineering'),
    ('B.Tech Computer Science and Engineering'),
    ('B.Tech Artificial Intelligence and Data Science'),
    ('B.Arch (Bachelor of Architecture)'),
    ('B.Pharm (Bachelor of Pharmacy)'),
    ('B.Sc. Nursing'),
    ('MBBS'),
    ('BDS (Bachelor of Dental Surgery)'),
    ('BAMS'),
    ('BHMS'),
    ('B.Sc. Biotechnology'),
    ('B.Sc. Microbiology'),
    ('B.Sc. Biochemistry'),
    ('B.Sc. Zoology'),
    ('B.Sc. Botany'),
    ('B.Sc. Chemistry'),
    ('B.Sc. Physics'),
    ('B.Sc. Mathematics'),
    ('B.Sc. Statistics'),
    ('B.Sc. Geology'),
    ('B.Sc. Environmental Science'),
    ('B.Sc. Food Technology'),
    ('B.Sc. Home Science'),
    ('B.Sc. Hotel Management'),
    ('BHM (Bachelor of Hotel Management)'),
    ('BMS (Bachelor of Management Studies)'),
    ('BMM (Bachelor of Mass Media)'),
    ('BJMC (Bachelor of Journalism and Mass Communication)'),
    ('BFA (Bachelor of Fine Arts)'),
    ('B.Ed (Bachelor of Education)'),
    ('LLB (Bachelor of Laws)')
ON CONFLICT (name) DO NOTHING;

INSERT INTO classes (name) VALUES
    ('Nursery'),
    ('Junior KG'),
    ('Senior KG'),
    ('Class 1'),
    ('Class 2'),
    ('Class 3'),
    ('Class 4'),
    ('Class 5'),
    ('Class 6'),
    ('Class 7'),
    ('Class 8'),
    ('Class 9'),
    ('Class 10'),
    ('Class 11'),
    ('Class 12')
ON CONFLICT (name) DO NOTHING;

INSERT INTO divisions (name) VALUES
    ('A'),
    ('B'),
    ('C'),
    ('D'),
    ('E'),
    ('F')
ON CONFLICT (name) DO NOTHING;

COMMIT;
