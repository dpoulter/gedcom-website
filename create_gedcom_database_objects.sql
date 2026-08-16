-- Create the gedcom_website tables.
--
-- Re-runnable: the drops below remove the tables in reverse dependency order
-- so the script can be applied repeatedly against the same database.

DROP TABLE IF EXISTS Family_Event_Detail;
DROP TABLE IF EXISTS Attributes;
DROP TABLE IF EXISTS Events;
DROP TABLE IF EXISTS Relationships;
DROP TABLE IF EXISTS Children;
DROP TABLE IF EXISTS families;
DROP TABLE IF EXISTS Places;
DROP TABLE IF EXISTS individuals;

-- Create the Individuals table
-- Parentage is held in the Children table, so it is deliberately not
-- duplicated here: two sources of truth previously made FatherID/MotherID
-- ambiguous in any query that joined the two tables.
CREATE TABLE individuals (
  Individual_ID VARCHAR(100) PRIMARY KEY,
  given_Name VARCHAR(100),
  surname varchar(100),
  Birth_Date varchar(100),
  Death_Date varchar(100),
  Gender CHAR(1),
  Occupation VARCHAR(100)
);

-- Create the Places table
CREATE TABLE Places (
  PlaceID INT AUTO_INCREMENT PRIMARY KEY,
  Name VARCHAR(100),
  UNIQUE KEY uq_places_name (Name)
);

create table families(
  family_id varchar(100) PRIMARY KEY,
  husband_id varchar(100),
  wife_id varchar(100),
  marriage_date varchar(100),
  FOREIGN KEY (husband_id) REFERENCES individuals(Individual_ID),
  FOREIGN KEY (wife_id) REFERENCES individuals(Individual_ID)
);

-- Create the Relationships table
-- One row per ordered (individual, spouse) pair. Marriage and divorce share
-- the row so that a couple who married and later divorced keeps both dates.
CREATE TABLE Relationships (
  RelationshipID INT AUTO_INCREMENT PRIMARY KEY,
  IndividualID varchar(100),
  SpouseID varchar(100),
  MarriageDate varchar(50),
  DivorceDate varchar(50),
  UNIQUE KEY uq_relationship_pair (IndividualID, SpouseID),
  FOREIGN KEY (IndividualID) REFERENCES individuals(Individual_ID),
  FOREIGN KEY (SpouseID) REFERENCES individuals(Individual_ID)
);

-- Create the Children table
-- The ID columns must match individuals.Individual_ID in type: GEDCOM xrefs
-- are strings such as 'I42', which an INT column silently stores as 0.
CREATE TABLE Children (
  ChildRelationshipID INT AUTO_INCREMENT PRIMARY KEY,
  ChildID VARCHAR(100) NOT NULL,
  FatherID VARCHAR(100),
  MotherID VARCHAR(100),
  KEY idx_children_child (ChildID),
  KEY idx_children_parents (FatherID, MotherID),
  FOREIGN KEY (ChildID) REFERENCES individuals(Individual_ID),
  FOREIGN KEY (FatherID) REFERENCES individuals(Individual_ID),
  FOREIGN KEY (MotherID) REFERENCES individuals(Individual_ID)
);

-- Create the Events table
CREATE TABLE Events (
  EventID INT AUTO_INCREMENT PRIMARY KEY,
  IndividualID VARCHAR(100),
  EventType VARCHAR(100),
  EventDate varchar(50),
  EventPlaceID INT,
  KEY idx_events_individual (IndividualID),
  FOREIGN KEY (IndividualID) REFERENCES individuals(Individual_ID),
  FOREIGN KEY (EventPlaceID) REFERENCES Places(PlaceID)
);

-- Create the Family Event Detail table
CREATE TABLE Family_Event_Detail (
  FamilyEventDetailID INT AUTO_INCREMENT PRIMARY KEY,
  HusbandIndividualID VARCHAR(100),
  WifeIndividualID VARCHAR(100),
  EventID INT,
  FOREIGN KEY (EventID) REFERENCES Events(EventID),
  FOREIGN KEY (HusbandIndividualID) REFERENCES individuals(Individual_ID),
  FOREIGN KEY (WifeIndividualID) REFERENCES individuals(Individual_ID)
);

-- Create the Attributes table
CREATE TABLE Attributes (
  AttributeID INT AUTO_INCREMENT PRIMARY KEY,
  IndividualID VARCHAR(100),
  AttributeType VARCHAR(100),
  AttributeValue VARCHAR(255),
  FOREIGN KEY (IndividualID) REFERENCES individuals(Individual_ID)
);
