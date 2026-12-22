"""
Manual email-service diagnostic.
Sends a test email to verify email configuration is working
"""

import os
import sys
from email_service import EmailService
from email_templates import org_name, render

def test_email():
    """Send a test email"""
    print("=" * 60)
    print("EMAIL SERVICE TEST")
    print("=" * 60)
    
    # Get recipient email
    test_email = input("\nEnter recipient email address: ").strip()
    
    if not test_email:
        print(" No email address provided")
        return
    
    print(f"\n Sending test email to: {test_email}")
    print("=" * 60)
    
    # Initialize email service
    email_service = EmailService()
    
    try:
        # Send the email
        success = email_service._send_email(
            recipient_email=test_email,
            recipient_name="Test User",
            email_type="test",
            **render("test", f"{org_name()} - Email Service Test"),
        )
        
        if success:
            print("\n TEST EMAIL SENT SUCCESSFULLY!")
            print(f"   Check inbox: {test_email}")
            print("   Email service is working correctly")
        else:
            print("\n FAILED TO SEND TEST EMAIL")
            print("   Please check your email configuration")
            
    except Exception as e:
        print(f"\n ERROR: {e}")
        print("   Email service encountered an error")

if __name__ == "__main__":
    test_email()
