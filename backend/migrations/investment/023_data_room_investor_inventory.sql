-- Curated investor reading material found in Google Drive and OneDrive, 6 December 2026.
-- These records are intentionally unpublished: owner-only or named-user sharing
-- must be replaced by verified investor read access before publication.
INSERT INTO data_room_documents
 (category_id,document_name,document_group,file_url,source_file_id,file_size,
  version,status,visibility,is_current,description)
VALUES
 (3,'Investor pitch deck','pitch_deck',
  'https://drive.google.com/file/d/1H4KOMmAsZf3a5LIdM50zvSrMoXmp-zlm/view',
  '1H4KOMmAsZf3a5LIdM50zvSrMoXmp-zlm',2320152,'3.0','review','investor',false,
  'Latest December 2026 PDF edition. Awaiting investor read access and publication review.'),
 (3,'Investment memorandum — October 2025','investment_memorandum',
  'https://drive.google.com/file/d/1itd0eE_RhhykP2gkQannvoRSJCDPWsgP/view',
  '1itd0eE_RhhykP2gkQannvoRSJCDPWsgP',1679250,'2025.10','review','investor',false,
  'Historical investor memorandum. Review content and sharing before release.'),
 (3,'Investor data room cover note','investor_data_room_guide',
  'https://drive.google.com/file/d/11bjD5p7CsSLFfakOe0h-bFLcsKicwGIm/view',
  '11bjD5p7CsSLFfakOe0h-bFLcsKicwGIm',2669,'2025.09','review','investor',false,
  'Historical cover note; review against the current publication index.'),
 (3,'Investor term sheet — July 2026','investor_term_sheet',
  'https://citizenpayenterprise-my.sharepoint.com/personal/pule_citizenpay_co_za/Documents/CITIZEN%20DIGITAL%20LTD/04%20FUNDING%20%26%20INVESTORS/04.3_Funding_and_Investment/TERM%20SHEET/Investor%20Term%20Sheet%20Citizen%20Digital%20July%202026.pdf?web=1',
  'onedrive:017I44Y7CCLDD4CMAVSRHZHOG6WDFUY4EP',1203536,'2026.07','review','investor',false,
  'OneDrive PDF. Named-user access only; publish after investor sharing is verified.'),
 (3,'Investor term sheet — April 2026','investor_term_sheet',
  'https://citizenpayenterprise-my.sharepoint.com/personal/pule_citizenpay_co_za/Documents/CITIZEN%20DIGITAL%20LTD/04%20FUNDING%20%26%20INVESTORS/04.3_Funding_and_Investment/TERM%20SHEET/Investor%20Term%20Sheet%20Citizen%20Digital%20April%202026.pdf?web=1',
  'onedrive:017I44Y7DD5KSLPNHOUNAYVIVCRWI2AZDP',1257191,'2026.04','review','investor',false,
  'Earlier OneDrive PDF edition; retained for version history after access review.'),
 (2,'Integrated financial model','integrated_financial_model',
  'https://citizenpayenterprise-my.sharepoint.com/personal/pule_citizenpay_co_za/Documents/CITIZEN%20DIGITAL%20LTD/04%20FUNDING%20%26%20INVESTORS/CD-SI-05%20Integrated%20Banking%20Financial%20Model%20v3.1/Citizen_Digital_Integrated_Financial_Model_v3.1.xlsx?web=1',
  'onedrive:017I44Y7G4ASRRE6W5PVCZVJA4O73NHHFL',113942,'3.1','review','investor',false,
  'OneDrive workbook. Financial and sharing review required before investor release.'),
 (1,'Shareholder memorandum','shareholder_memorandum',
  'https://drive.google.com/file/d/1xxmmVWJn3U3IGqiB9Tb8G9Yqo2f8Zww9/view',
  '1xxmmVWJn3U3IGqiB9Tb8G9Yqo2f8Zww9',1273592,'2025.12','review','investor',false,
  'Historical shareholder communication; confirm audience and sharing before publication.')
ON CONFLICT (source_file_id) DO NOTHING;
