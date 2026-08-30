-- Schema for the GEDCOM website database (MySQL / MariaDB).
--
-- Usage:
--   mysql -u <user> -p gedcom_website < create_gedcom_database_objects.sql
--
-- Running this script drops and recreates every table, so it destroys any data
-- already loaded. read_gedcom.py clears the tables itself on each import, so
-- you only need to run this once when setting the database up.
--
-- Design notes:
--   * Individual keys are the GEDCOM xref strings (@I123@ -> I123), so every
--     column that points at an individual is VARCHAR(100) to match the primary
--     key. Mismatched types were why the original Children/Attributes tables
--     could not be created.
--   * Dates stay VARCHAR because GEDCOM dates are free text ("ABT 1850",
--     "BEF 12 MAR 1901") and will not fit a DATE column.
--   * individuals.FatherID / MotherID are deliberately *not* foreign keys.
--     Real-world GEDCOM files reference individuals that were never exported,
--     and a hard constraint would reject the whole import. read_gedcom.py
--     validates these references in code instead.

SET FOREIGN_KEY_CHECKS = 0;

DROP TABLE IF EXISTS Family_Event_Detail;
DROP TABLE IF EXISTS Attributes;
DROP TABLE IF EXISTS Events;
DROP TABLE IF EXISTS Children;
DROP TABLE IF EXISTS Relationships;
DROP TABLE IF EXISTS families;
DROP TABLE IF EXISTS Places;
DROP TABLE IF EXISTS individuals;

SET FOREIGN_KEY_CHECKS = 1;

-- Create the Individuals table
CREATE TABLE individuals (
  Individual_ID VARCHAR(100) NOT NULL PRIMARY KEY,
  Given_Name    VARCHAR(100),
  Surname       VARCHAR(100),
  Birth_Date    VARCHAR(100),
  Death_Date    VARCHAR(100),
  Gender        CHAR(1),
  FatherID      VARCHAR(100),
  MotherID      VARCHAR(100),
  Occupation    VARCHAR(100),
  INDEX idx_individuals_surname (Surname),
  INDEX idx_individuals_father (FatherID),
  INDEX idx_individuals_mother (MotherID)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- Create the Places table
CREATE TABLE Places (
  PlaceID INT AUTO_INCREMENT PRIMARY KEY,
  Name    VARCHAR(255) NOT NULL,
  UNIQUE KEY uq_places_name (Name)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- Create the Families table: one row per GEDCOM FAM record
CREATE TABLE families (
  family_id     VARCHAR(100) NOT NULL PRIMARY KEY,
  husband_id    VARCHAR(100),
  wife_id       VARCHAR(100),
  marriage_date VARCHAR(100),
  divorce_date  VARCHAR(100),
  INDEX idx_families_husband (husband_id),
  INDEX idx_families_wife (wife_id),
  CONSTRAINT fk_families_husband FOREIGN KEY (husband_id) REFERENCES individuals(Individual_ID),
  CONSTRAINT fk_families_wife    FOREIGN KEY (wife_id)    REFERENCES individuals(Individual_ID)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- Create the Relationships table.
-- Two rows per couple, one from each partner's point of view, so a page can be
-- built from a single lookup on IndividualID. FamilyID keeps the pair distinct
-- when somebody marries more than once.
CREATE TABLE Relationships (
  RelationshipID INT AUTO_INCREMENT PRIMARY KEY,
  IndividualID   VARCHAR(100) NOT NULL,
  SpouseID       VARCHAR(100),
  FamilyID       VARCHAR(100),
  MarriageDate   VARCHAR(100),
  DivorceDate    VARCHAR(100),
  INDEX idx_relationships_individual (IndividualID),
  UNIQUE KEY uq_relationships_pair (IndividualID, FamilyID),
  CONSTRAINT fk_relationships_individual FOREIGN KEY (IndividualID) REFERENCES individuals(Individual_ID),
  CONSTRAINT fk_relationships_spouse     FOREIGN KEY (SpouseID)     REFERENCES individuals(Individual_ID),
  CONSTRAINT fk_relationships_family     FOREIGN KEY (FamilyID)     REFERENCES families(family_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- Create the Children table: one row per child per family
CREATE TABLE Children (
  ChildRecordID INT AUTO_INCREMENT PRIMARY KEY,
  ChildID       VARCHAR(100) NOT NULL,
  FatherID      VARCHAR(100),
  MotherID      VARCHAR(100),
  FamilyID      VARCHAR(100),
  INDEX idx_children_child (ChildID),
  INDEX idx_children_father (FatherID),
  INDEX idx_children_mother (MotherID),
  UNIQUE KEY uq_children_family (ChildID, FamilyID),
  CONSTRAINT fk_children_child  FOREIGN KEY (ChildID)  REFERENCES individuals(Individual_ID),
  CONSTRAINT fk_children_father FOREIGN KEY (FatherID) REFERENCES individuals(Individual_ID),
  CONSTRAINT fk_children_mother FOREIGN KEY (MotherID) REFERENCES individuals(Individual_ID),
  CONSTRAINT fk_children_family FOREIGN KEY (FamilyID) REFERENCES families(family_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- Create the Events table: births, deaths, burials, marriages, divorces, ...
CREATE TABLE Events (
  EventID      INT AUTO_INCREMENT PRIMARY KEY,
  IndividualID VARCHAR(100),
  FamilyID     VARCHAR(100),
  EventType    VARCHAR(100) NOT NULL,
  EventDate    VARCHAR(100),
  EventPlaceID INT,
  INDEX idx_events_individual (IndividualID),
  INDEX idx_events_type (EventType),
  CONSTRAINT fk_events_individual FOREIGN KEY (IndividualID) REFERENCES individuals(Individual_ID),
  CONSTRAINT fk_events_family     FOREIGN KEY (FamilyID)     REFERENCES families(family_id),
  CONSTRAINT fk_events_place      FOREIGN KEY (EventPlaceID) REFERENCES Places(PlaceID)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- Create the Family Event Detail table: ties a family event to both partners
CREATE TABLE Family_Event_Detail (
  FamilyEventDetailID INT AUTO_INCREMENT PRIMARY KEY,
  EventID             INT NOT NULL,
  FamilyID            VARCHAR(100),
  HusbandIndividualID VARCHAR(100),
  WifeIndividualID    VARCHAR(100),
  INDEX idx_fed_event (EventID),
  CONSTRAINT fk_fed_event   FOREIGN KEY (EventID)             REFERENCES Events(EventID),
  CONSTRAINT fk_fed_family  FOREIGN KEY (FamilyID)            REFERENCES families(family_id),
  CONSTRAINT fk_fed_husband FOREIGN KEY (HusbandIndividualID) REFERENCES individuals(Individual_ID),
  CONSTRAINT fk_fed_wife    FOREIGN KEY (WifeIndividualID)    REFERENCES individuals(Individual_ID)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- Create the Attributes table: occupation, religion, education, ...
CREATE TABLE Attributes (
  AttributeID    INT AUTO_INCREMENT PRIMARY KEY,
  IndividualID   VARCHAR(100) NOT NULL,
  AttributeType  VARCHAR(100) NOT NULL,
  AttributeValue VARCHAR(255),
  INDEX idx_attributes_individual (IndividualID),
  CONSTRAINT fk_attributes_individual FOREIGN KEY (IndividualID) REFERENCES individuals(Individual_ID)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
