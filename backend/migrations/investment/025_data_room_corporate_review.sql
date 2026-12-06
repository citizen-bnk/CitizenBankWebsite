-- Further Citizen Digital source inventory, 6 December 2026.
-- Corporate and licensing records are not investor publications by default.
INSERT INTO data_room_documents
 (category_id,document_name,document_group,file_url,source_file_id,file_size,
  version,status,visibility,is_current,description)
VALUES
 (1,'Citizen Digital company registration extract','company_registration_extract',
  'https://citizenpayenterprise-my.sharepoint.com/personal/pule_citizenpay_co_za/Documents/CITIZEN%20DIGITAL%20LTD/09%20REGULATORY%20%26%20BANKING%20LICENCE/08_DATA_ROOM_CBL_Submission/01%20-%20CORPORATE%20%26%20GOVERNANCE/01.1_TRADERS%20LICENCE/Business_Extract-CITIZEN_DIGITAL_LTD-99073.pdf?web=1',
  'onedrive:017I44Y7FI5QUWUP46TFEYM5SZWKTSPQ4K',435413,'2026','review','admin',false,
  'Company extract from the CBL submission folder. Verify the approved copy before investor release.'),
 (4,'CBL business plan — submission pack','cbl_business_plan',
  'https://citizenpayenterprise-my.sharepoint.com/personal/pule_citizenpay_co_za/Documents/CITIZEN%20DIGITAL%20LTD/09%20REGULATORY%20%26%20BANKING%20LICENCE/CBL_SUBMISSION/Branded_Submission_Pack_v2/05_Business_Plan_and_Financials/05-1_Business_Plan.docx?web=1',
  'onedrive:017I44Y7DS65AWVZ3JQRBJGY7DDZ7B7FT4',285314,'2','review','admin',false,
  'Regulatory submission working copy. Internal review required.'),
 (1,'Citizen Digital constitution','company_constitution',
  'https://citizenpayenterprise-my.sharepoint.com/personal/pule_citizenpay_co_za/Documents/CITIZEN%20DIGITAL%20LTD/01%20COMPANY%20%26%20GOVERNANCE/Constitution/CITIZEN%20DIGITAL%20BANK%20CONSTITUTION%20EDITION%202.docx?web=1',
  'onedrive:017I44Y7D3V5VX5NEV25FJLPGKBSOAVGNX',5728350,'2','review','admin',false,
  'Corporate constitution edition 2. Confirm adopted status before release.'),
 (2,'Confidential finance brief','confidential_finance_brief',
  'https://citizenpayenterprise-my.sharepoint.com/personal/pule_citizenpay_co_za/Documents/CITIZEN%20DIGITAL%20LTD/04%20FUNDING%20%26%20INVESTORS/04.3_Funding_and_Investment/Citizen_Digital_Confidential_Finance_Brief_Final.pdf?web=1',
  'onedrive:017I44Y7DJZRA6VRMZZRHJOJTOHUWAYAOK',8531639,'2026.12','review','admin',false,
  'Confidential finance brief. Financial sign-off and audience review required.')
ON CONFLICT (source_file_id) DO NOTHING;
